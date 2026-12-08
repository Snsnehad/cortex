/** The passage an answer cites (TASK-12.09): file, pages, section and the quoted snippet. */

import { Link } from 'react-router'

import { buttonVariants } from '@/components/ui/button'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet'

import { type Citation, pagesLabel } from './answer'

export function SourcePanel({
  citation,
  open,
  knowledgeBaseId,
  onClose,
}: {
  /** Kept while the panel closes, so it slides out with its content. */
  citation: Citation | null
  open: boolean
  knowledgeBaseId: string
  onClose: () => void
}) {
  return (
    <Sheet open={open && citation !== null} onOpenChange={(next) => !next && onClose()}>
      <SheetContent side="right" className="w-full sm:max-w-md">
        {citation && <Source citation={citation} knowledgeBaseId={knowledgeBaseId} />}
      </SheetContent>
    </Sheet>
  )
}

function Source({ citation, knowledgeBaseId }: { citation: Citation; knowledgeBaseId: string }) {
  const pages = pagesLabel(citation)
  return (
    <>
      <SheetHeader className="pr-12">
        <SheetTitle>Source {citation.marker}</SheetTitle>
        <SheetDescription className="break-words">{citation.document_filename}</SheetDescription>
      </SheetHeader>
      <div className="space-y-4 overflow-y-auto px-4 pb-4">
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
          <dt className="text-muted-foreground">Pages</dt>
          <dd>{pages ?? 'Not paged'}</dd>
          {citation.section_path && (
            <>
              <dt className="text-muted-foreground">Section</dt>
              <dd className="break-words">{citation.section_path}</dd>
            </>
          )}
        </dl>
        <figure className="space-y-1">
          <figcaption className="text-xs font-medium text-muted-foreground">Passage</figcaption>
          <blockquote className="rounded-md border-l-4 border-primary/40 bg-muted/50 p-3 text-sm whitespace-pre-wrap break-words">
            {citation.snippet}
          </blockquote>
        </figure>
        {citation.document_id === null ? (
          <p className="text-sm text-muted-foreground">
            This document has since been deleted from the knowledge base.
          </p>
        ) : (
          <Link
            to={`/knowledge-bases/${encodeURIComponent(knowledgeBaseId)}`}
            className={buttonVariants({ variant: 'outline', size: 'sm' })}
          >
            Open the knowledge base
          </Link>
        )}
      </div>
    </>
  )
}
