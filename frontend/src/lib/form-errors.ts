/**
 * Placing an API refusal in a form (TASK-12.05, shared since 12.07): a VALIDATION_ERROR names
 * fields by `loc`, and each message goes next to the field it names.
 */

import type { ApiError } from '@/api'

export type FieldErrors<F extends string> = Partial<Record<F, string>>

/** Messages for the fields this form has (several for one field are joined). */
export function apiFieldErrors<F extends string>(
  error: ApiError,
  fieldNames: readonly F[],
): FieldErrors<F> {
  const fields: FieldErrors<F> = {}
  for (const fieldError of error.fieldErrors) {
    const name = fieldError.loc[fieldError.loc.length - 1]
    if (typeof name === 'string' && (fieldNames as readonly string[]).includes(name)) {
      const key = name as F
      fields[key] = fields[key] ? `${fields[key]} ${fieldError.msg}` : fieldError.msg
    }
  }
  return fields
}

/** Characters as the API counts them (Python counts code points, not UTF-16 units). */
export function characters(text: string): number {
  return [...text].length
}
