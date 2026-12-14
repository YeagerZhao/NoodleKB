import { memo } from 'react'
import DOMPurify from 'dompurify'
import { renderMarkdown } from './markdown'

// Only verified evidence IDs from the response can create navigation buttons in chat.
export default memo(function ChatMarkdown({text}:{text:string}) {
  try {
    const rendered=renderMarkdown(text).html
    const html=rendered.includes('<button') || rendered.includes('<input')
      ? DOMPurify.sanitize(rendered,{USE_PROFILES:{html:true,mathMl:true},FORBID_TAGS:['button','input']})
      : rendered
    return <div className="chat-markdown" dangerouslySetInnerHTML={{__html:html}}/>
  } catch {
    return <p>{text}</p>
  }
})
