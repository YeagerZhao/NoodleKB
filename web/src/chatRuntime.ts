import type { ChatInput, ChatTurn } from './workbenchChatTransport'
import type { FixedSource } from './readerModel'

// Only the current file already validated by the reader may follow navigation.
export function conversationScope(selected:FixedSource[],browse:ChatInput['browse_scope'],
    folder:string,following:boolean,edit?:FixedSource) {
  if (edit) return {selected_sources:[edit]}
  return {
    selected_sources:selected,
    browse_scope:browse,
    current_folder:folder || undefined,
    following_source:following && selected.length===1 && !browse ? true : undefined,
  }
}

// Several turns may refer to one plan. Only the last has live controls.
export function lastPlanTurn(turns:ChatTurn[], id?:string) {
  for (let i=turns.length-1;i>=0;i--) {
    if (turns[i].status==='running' || turns[i].status==='forbidden') continue
    const result=turns[i].result?.organization
    const planId=result?.plan_id ?? result?.plan?.plan_id
    if (planId && (!id || planId===id)) return turns[i]
  }
}

// An explicit null also guards the first plan in this tab. The ID is only
// a precondition, never an instruction to select a plan from another tab.
export function expectedPlanId(thread:string|undefined, latest:ChatTurn|undefined) {
  if (!thread || latest?.thread_id!==thread) return null
  const receipt=latest.result?.organization
  return receipt?.plan_id ?? receipt?.plan?.plan_id ?? null
}
