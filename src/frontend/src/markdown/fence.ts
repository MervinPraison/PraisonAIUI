/**
 * Markdown for a piece of code: a fenced block whose fence is longer than any
 * backtick run inside the code, so the code can never close it early. Used
 * where code arrives as data (chat `code` elements, the `code` block) and is
 * shown through the one Markdown renderer (Shiki, copy, download).
 */
export function fenced(code: string, language: string): string {
  const longest = Math.max(0, ...(code.match(/`+/g) ?? []).map((run) => run.length))
  const fence = '`'.repeat(Math.max(3, longest + 1))
  const lang = /^[\w#+.-]{1,32}$/.test(language) ? language : ''
  return `${fence}${lang}\n${code}\n${fence}`
}

const UPGRADABLE_MERMAID =
  /^\s*(?:---\r?\n[\s\S]*?\r?\n---\r?\n\s*)?(?:%%[^\n]*\r?\n\s*)*(?:(?:flowchart|graph)\s+(?:LR|RL|TB|TD|BT)\b|sequenceDiagram\b|classDiagram(?:-v2)?\b|stateDiagram(?:-v2)?\b|erDiagram\b|journey\b|gantt\b|pie\b|quadrantChart\b|requirementDiagram\b|gitGraph\b|C4(?:Context|Container|Component|Dynamic|Deployment)\b|mindmap\b|timeline\b|zenuml\b|sankey(?:-beta)?\b|xychart(?:-beta)?\b|block(?:-beta)?\b|packet(?:-beta)?\b|kanban\b|architecture(?:-beta)?\b|radar(?:-beta)?\b|treemap(?:-beta)?\b|venn(?:-beta)?\b)/i
const MERMAID_OPT_OUT = /^\s*%%\s*(?:visual|diagram)\s*:\s*off\b/im

export function isUpgradableMermaid(text: string): boolean {
  return !MERMAID_OPT_OUT.test(text) && UPGRADABLE_MERMAID.test(text)
}
