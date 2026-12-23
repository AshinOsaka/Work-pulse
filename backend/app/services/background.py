
"""Background jobs: notification dispatch, alert scanning, screenshot retention, report generation, cache warming.

In production these run in the dedicated worker process (`python -m app.worker`, the `worker` service in Compose),
and API processes set `BACKGROUND_JOBS=false` so request handling never competes with heavy background work.
For a single-process setup (development) the API runs them itself. Running them in several processes at once is
safe either way: queues are claimed atomically and cluster-wide jobs hold leases, so each piece of work happens once.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from pymongo.asynchronous.database import AsyncDatabase

from app.core.broker import Broker
from app.core.config import Settings
from app.core.object_storage import ObjectStorage
from app.core.signed_urls import UrlSigner
from app.repositories.company import CompanyRepository
from app.repositories.dialync import DialyncCallRepository, DialyncConnectionRepository
from app.repositories.organization import EmployeeRepository
from app.services.auto_reports.job import AutoReportJob
from app.services.dialync.sync import DialyncSync
from app.services.email_service import EmailSender
from app.services.notifications.notifier import Dispatcher, Notifier
from app.services.notifications.scanner import AlertScanner
from app.services.productivity.finalizer import ActivityFinalizer
from app.services.productivity.warmer import ProductivityWarmer
from app.services.reports.worker import ReportWorker
from app.services.retention import run_retention
from app.services.screenshots.request_worker import ScreenshotRequestWorker
from app.websocket.manager import ConnectionManager

logger = logging.getLogger(__name__)


class BackgroundJobs:
    def __init__(
        self,
        *,
        db: AsyncDatabase[dict[str, Any]],
        settings: Settings,
        broker: Broker,
        storage: ObjectStorage,
        signer: UrlSigner,
        sockets: ConnectionManager,
        email: EmailSender,
        notifier: Notifier,
    ) -> None:
        from app.api.deps import (
            build_report_engine,
            get_presence_service,
            get_productivity_service,
            get_scope_service,
        )

        self._db = db
        self._settings = settings
        self._broker = broker
        self._storage = storage
        self.dispatcher = Dispatcher(notifier, db, settings, sockets, email, broker)
        self.scanner = AlertScanner(db, settings, notifier, broker)
        self.reports = ReportWorker(
            db, storage, settings, lambda: build_report_engine(db, settings, storage, signer)
        )
        self.screenshot_requests = ScreenshotRequestWorker(db, storage, settings)
        self.warmer = ProductivityWarmer(
            db, settings, broker, lambda: get_productivity_service(db, settings, get_scope_service(db))
        )
        self.finalizer = ActivityFinalizer(
            db, settings, broker, lambda: get_productivity_service(db, settings, get_scope_service(db))
        )
        self.auto_reports = AutoReportJob(
            db,
            settings,
            broker,
            email,
            notifier,
            lambda: get_productivity_service(db, settings, get_scope_service(db)),
            lambda: get_presence_service(db, settings, get_scope_service(db)),
        )

        self._dialync_sync = DialyncSync(
            connection_repository=DialyncConnectionRepository(db),
            call_repository=DialyncCallRepository(db),
            employee_repository=EmployeeRepository(db),
            company_repository=CompanyRepository(db),
            settings=settings,
        )

        self._retention: asyncio.Task[None] | None = None
        self._dialync_task: asyncio.Task[None] | None = None
        self.running = False

    async def _run_dialync_sync(self) -> None:
        """Run Dialync polling under one cluster-wide lease."""
        interval = self._settings.dialync_sync_interval_seconds

        while True:
            try:
                if await self._broker.lease("dialync-sync", interval * 3):
                    await self._dialync_sync.sync_all()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Dialync background sync failed")

            await asyncio.sleep(interval)

    async def start(self) -> None:
        await self.dispatcher.start()
        self.scanner.start()
        self._retention = asyncio.create_task(
            run_retention(self._db, self._storage, self._settings, self._broker), name="screenshot-retention"
        )
        await self.reports.start()
        await self.screenshot_requests.start()
        self.warmer.start()
        self.finalizer.start()
        self.auto_reports.start()

        self._dialync_task = asyncio.create_task(
            self._run_dialync_sync(), name="dialync-sync"
        )

        self.running = True
        logger.info("Background jobs started")

    async def stop(self) -> None:
        if not self.running:
            return

        if self._dialync_task:
            self._dialync_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._dialync_task
            self._dialync_task = None

        await self.auto_reports.stop()
        await self.finalizer.stop()
        await self.warmer.stop()
        await self.screenshot_requests.stop()
        await self.reports.stop()
        await self.scanner.stop()
        await self.dispatcher.stop()

        if self._retention:
            self._retention.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._retention
            self._retention = None

        self.running = False
