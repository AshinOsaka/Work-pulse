import { StatusDot } from '@/components/common/status'
import { EMPLOYEE_STATE } from '@/features/dialync/meta'
import type { DialyncEmployeeStateValue } from '@/types/api'

/** An employee's Dialync state, as a dot and a label (the description is the hover text). */
export function DialyncStateBadge({ state }: { state: DialyncEmployeeStateValue }) {
  const meta = EMPLOYEE_STATE[state]
  return (
    <span className="inline-flex items-center gap-1.5 text-[13px] whitespace-nowrap" title={meta.description}>
      <StatusDot tone={meta.tone} />
      {meta.label}
    </span>
  )
}
