import { Marked } from 'marked'
import type { Token, Tokens } from 'marked'
import DOMPurify from 'dompurify'
import katex from 'katex'
import { MANAGED_IMAGE, readRef } from './readerModel'

type Formula = Tokens.Generic & { expression: string }
const escape = (value: string) => value.replace(/&/g, '&amp;').replace(/</g, '&lt;')
  .replace(/>/g, '&gt;').replace(/"/g, '&quot;')
function formula(display: boolean) {
  const rule = display ? /^(?:\$\$[ \t]*\n?([\s\S]+?)\$\$[ \t]*(?:\n|$)|\\\[([\s\S]+?)\\\][ \t]*(?:\n|$))/ :
    /^(?:\$(?![\s$])([^$\n]+?)\$(?![$\d])|\\\((.+?)\\\)|\$\$([^\n]+?)\$\$|\\\[(.+?)\\\])/
  const name = display ? 'mathBlock' : 'mathInline'
  return {
    name, level: display ? 'block' as const : 'inline' as const,
    tokenizer(input: string) {
      const match = rule.exec(input)
      return match ? {type: name, raw: match[0], expression: (match[1] || match[2] || match[3] || match[4]).trim()} : undefined
    },
    renderer(token: Token) {
      const expression = (token as Formula).expression
      return expression.length > 5000 ? escape(expression) : katex.renderToString(expression, {
        displayMode: display || token.raw.startsWith('$$') || token.raw.startsWith('\\['), output: 'mathml', throwOnError: false, trust: false, maxExpand: 200, maxSize: 12,
      })
    },
  }
}

export function renderMarkdown(markdown: string, imageUrl?: (asset: string) => string) {
  let n = 0
  const marker = new Marked({gfm: true, async: false})
  marker.use({
    extensions: [
      {...formula(true), start: (input: string) => {
        const index=input.search(/\n(?:\$\$|\\\[)/)
        return index<0 ? undefined : index+1
      }},
      {...formula(false), start: (input: string) => input.search(/\$|\\[([]/)},
    ],
    renderer: {
      html: () => '',
      heading(token) {
        const index = ++n
        return '<h' + token.depth + ' data-heading="' + index + '">' +
          this.parser.parseInline(token.tokens) + '</h' + token.depth + '>'
      },
      link(token) {
        const label = this.parser.parseInline(token.tokens)
        return readRef(token.href) ? '<button type="button" class="source-reference" data-source="' +
          escape(token.href) + '">' + label + '</button>' : label
      },
      image(token) {
        const alt = escape(token.text)
        return imageUrl && MANAGED_IMAGE.test(token.href)
          ? '<img src="' + escape(imageUrl(token.href)) + '" alt="' + alt + '" loading="lazy">'
          : '<span class="image-unavailable">' + (alt || '配图不可用') + '</span>'
      },
    },
  })
  const tokens = marker.lexer(markdown)
  let line = 1
  const headingLines: number[] = []
  for (const token of tokens) {
    if (token.type === 'heading') headingLines.push(line)
    line += token.raw.split('\n').length - 1
  }
  const html = DOMPurify.sanitize(marker.parser(tokens), {
    USE_PROFILES: {html: true, mathMl: true},
    FORBID_TAGS: ['form', 'iframe', 'style', 'svg', 'video', 'audio', 'annotation', 'annotation-xml'],
    // KaTeX stores the TeX source in annotation. Removing only the tag displays it twice.
    ADD_FORBID_CONTENTS: ['annotation', 'annotation-xml'],
  })
  return {html, headingLines}
}
