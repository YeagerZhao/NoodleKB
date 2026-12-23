import type { Generation } from './api'

// A failed single-note review freezes the writer's omissions. Resuming the same
// job would replay that draft. Books have their own explicit chapter restart.
export function generationActions(job: Generation & {book?:unknown}) {
  const failed = job.state === 'FAILED'
  return {
    draft: failed && !job.book && job.result?.draft_available === true,
    resume: failed && (Boolean(job.book) || job.error_code !== 'GENERATION_DRAFT_NOT_READY'),
  }
}
