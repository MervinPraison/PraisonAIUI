/**
 * Unit tests for PraisonAIUI interactive animated diagrams (`diagram` / `visual` / `praisonai-visual` / `mermaid`):
 * - Shared `aidiagram` engine, OpenShip parity, R9 security boundaries
 * - All 8 layouts (incl. cycle-safe 4-col graph layering & numbered self-call sequence)
 * - Semantic fidelity regressions: `A<-->B` bidirectional arrows, `Note over B: Manual approval required`,
 *   unsupported/opted-out/truncated fallback preserving original source, multi-diagram isolation, SSR & fenceRegistry
 */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import {
  compileDiagram,
  listLayouts,
  mermaidToDiagram,
  parseDiagramSpec,
  registerLayout,
  safeHref,
  sceneToSvg,
} from 'aidiagram-js'
import { getFenceViewer } from '@/markdown/fenceRegistry'
import VisualDiagram from './VisualDiagram'

const OPENSHIP_YAML = `
type: flow
label: "OpenShip turns a feature branch into a reviewed, CI-green draft PR."
eyebrow: OpenShip · Powered by PraisonAI
numbered: true
steps:
  - title: praisonai ship
    note: "Secret guard, AI PR text, draft PR"
    description: "Validates branch, guards secrets, creates draft PR."
    code: "praisonai ship"
    href: "/docs/openship"
  - title: Self-Review
    note: "Lockfile-filtered diff, typed findings"
  - title: PR Steward
    note: "Fix CI, conflicts & threads (3-try cap)"
    highlight: true
  - title: Approvals & You Merge
    note: ".praisonai/approvals.yml; human merges"
back: {from: 4, to: 3, label: "needs changes"}
`

test('shared aidiagram registry exposes all 24 layouts and allows custom layout plugins', () => {
  assert.deepEqual(listLayouts(), [
    'block', 'class', 'er', 'fan', 'flow', 'gantt', 'gitgraph', 'graph',
    'journey', 'kanban', 'loop', 'map', 'mindmap', 'packet', 'pie', 'quadrant',
    'radar', 'sankey', 'sequence', 'stack', 'timeline', 'treemap', 'venn', 'xychart',
  ])
  registerLayout('custom-test', (sp) => ({
    type: 'custom-test', width: 480, height: 100, label: sp.label,
    shapes: [{ kind: 'rect', x: 10, y: 10, w: 460, h: 80, rx: 10, cls: 'card', nodeId: 'c1' }],
    nodes: [{ id: 'c1', index: 0, title: 'Custom', x: 10, y: 10, w: 460, h: 80, connectedNodeIds: [], connectedEdgeIndices: [] }],
    edges: [], stepMode: 'nodes',
  }))
  const parsed = parseDiagramSpec('type: custom-test\nlabel: Custom')
  assert.equal(parsed.ok, true)
  if (parsed.ok) assert.equal(compileDiagram(parsed.spec).type, 'custom-test')
})

test('parseDiagramSpec & safeHref enforce R9 security boundaries', () => {
  assert.equal(safeHref('/docs/intro'), '/docs/intro')
  assert.equal(safeHref('https://praison.ai/docs'), 'https://praison.ai/docs')
  assert.equal(safeHref('javascript:alert(1)'), undefined)
  assert.equal(safeHref('data:text/html,<script>1</script>'), undefined)
  assert.equal(safeHref('//evil.example/a'), undefined)

  const parsed = parseDiagramSpec(JSON.stringify({
    type: 'flow', label: 'Security',
    theme: { light: { acc: 'url(https://attacker.example/x)', ink: '#112233' }, dark: { bg: 'expression(1)' } },
    steps: [{ title: 'A', href: 'javascript:alert(1)' }, { title: 'B', href: 'https://praison.ai' }],
  }))
  assert.equal(parsed.ok, true)
  if (!parsed.ok) return
  assert.equal(parsed.spec.theme?.light?.acc, undefined)
  assert.equal(parsed.spec.theme?.light?.ink, '#112233')
  const scene = compileDiagram(parsed.spec)
  assert.equal(scene.nodes[0].href, undefined)
  assert.equal(scene.nodes[1].href, 'https://praison.ai')
  assert.ok(!sceneToSvg(scene, 'light').includes('attacker.example'))
})

test('all 8 layouts compile cleanly with cycle-safe graph layering and numbered self-messages', () => {
  const specs: Record<string, string> = {
    flow: OPENSHIP_YAML,
    fan: 'type: fan\nlabel: Fan\nsource: Agent\ntargets: [docker, subprocess, sandlock, ssh, e2b, modal, daytona, novita]',
    loop: 'type: loop\nlabel: Loop\ncenter: [Plan, then, act]\nnodes: [Plan, {title: Act, highlight: true}, Check, Learn]',
    stack: 'type: stack\nlabel: Stack\nouter_dashed: true\nlayers: [{title: Harness, detail: "tools="}, {title: Context}, {title: Prompt}]',
    timeline: 'type: timeline\nlabel: Timeline\nevents: [before_agent, {title: before_tool, highlight: true}, after_agent]',
    map: 'type: map\nlabel: Map\nleft: [{items: [Slack]}]\ncenter: {title: Core, badge: MIT, chips: [Bot, CLI]}\nright: [{accent: true, items: [Ollama]}]',
    graph: 'type: graph\nlabel: Router DAG\ndirection: LR\nnodes: [{id: c, title: Client}, {id: r, title: Router, highlight: true}, {id: k, title: Coder}, {id: d, title: Docs}, {id: v, title: Verify}]\nedges: [{from: c, to: r, label: req}, {from: r, to: k}, {from: r, to: d}, {from: k, to: v}, {from: d, to: v}, {from: v, to: r, label: retry, fallback: true}]',
    sequence: 'type: sequence\nlabel: Seq\nnumbered: true\nactors: [UI, API, LLM]\nmessages: [{from: UI, to: API, label: POST}, {from: API, to: API, label: mint}, {from: API, to: LLM, label: run}]',
  }
  for (const [kind, yaml] of Object.entries(specs)) {
    const parsed = parseDiagramSpec(yaml)
    assert.equal(parsed.ok, true, `${kind} parse`)
    if (!parsed.ok) continue
    const scene = compileDiagram(parsed.spec)
    assert.equal(scene.type, kind)
    if (kind === 'graph') {
      const xs = new Set(scene.nodes.map((n) => n.x))
      assert.equal(xs.size, 4, 'graph with fallback cycle must preserve 4 forward columns')
    }
    if (kind === 'sequence') {
      assert.ok(scene.shapes.some((s) => s.kind === 'text' && s.text === '02 mint'), 'self-message must be numbered when numbered: true')
    }
    for (const mode of ['light', 'dark'] as const) {
      const svg = sceneToSvg(scene, mode)
      assert.ok(svg.startsWith('<svg xmlns="http://www.w3.org/2000/svg"') && svg.includes('prefers-reduced-motion') && svg.includes('</svg>'))
    }
  }
})

test('VisualDiagram renders interactive toolbar, SVG nodes, streaming skeleton, error state, and fenceRegistry (diagram + visual + praisonai-visual)', () => {
  const html = renderToStaticMarkup(createElement(VisualDiagram, { content: OPENSHIP_YAML }))
  const visible = html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ')
  assert.ok(html.includes('data-aiui-visual="ready"') && visible.includes('01 praisonai ship') && visible.includes('03 PR Steward'))
  assert.ok(!html.includes('aria-live='), 'VisualDiagram must not emit aria-live inside articles (breaks Radix hideOthers + Listen to page)')
  assert.ok(html.includes('aiui-v-packet'), 'animated flow packet pulses render on active paths')
  assert.ok(renderToStaticMarkup(createElement(VisualDiagram, { content: 'type: flow\nsteps:', streaming: true })).includes('data-aiui-visual="streaming"'))
  assert.ok(renderToStaticMarkup(createElement(VisualDiagram, { content: 'type: nope\nlabel: x' })).includes('data-aiui-visual="error"'))
  assert.ok(getFenceViewer('diagram') && getFenceViewer('visual') && getFenceViewer('praisonai-visual'))
})

test('Mermaid fidelity regressions: bidirectional A<-->B, sequence Note over B, and faithful fallback on unsupported/truncated fences', () => {
  // 1. Bidirectional arrow must visibly render both arrowheads (start + end)
  const bidir = 'flowchart LR\n  A<-->B\n'
  const bidirHtml = renderToStaticMarkup(createElement(VisualDiagram, { content: bidir, language: 'mermaid', fallback: createElement('div', { 'data-classic-fallback': 'yes' }) }))
  assert.ok(bidirHtml.includes('data-aiui-visual="ready"'))
  assert.ok(bidirHtml.includes('data-bidirectional="true"'))
  assert.ok(bidirHtml.includes('data-arrow="start"'), 'bidirectional edge must render start arrowhead')
  assert.ok(bidirHtml.includes('data-arrow="end"'), 'bidirectional edge must render end arrowhead')
  assert.ok(!bidirHtml.includes('data-classic-fallback'))

  // 2. Sequence note must visibly render text anchored over participant B
  const seqNote = 'sequenceDiagram\n  A->>B: File\n  Note over B: Manual approval required\n'
  const seqHtml = renderToStaticMarkup(createElement(VisualDiagram, { content: seqNote, language: 'mermaid', fallback: createElement('div', { 'data-classic-fallback': 'yes' }) }))
  assert.ok(seqHtml.includes('data-aiui-visual="ready"'))
  assert.ok(seqHtml.includes('Manual approval required'), 'sequence note text must be visible')
  assert.ok(seqHtml.includes('class="noteBox"'), 'sequence note card must render')
  assert.ok(!seqHtml.includes('data-classic-fallback'))

  // 3. Three-step PR flowchart with subgraphs
  const prFlow = `flowchart LR
  A[Open pull request] --> B[Review changes]
  B --> C[Maintainer decides whether to merge]`
  const prHtml = renderToStaticMarkup(createElement(VisualDiagram, { content: prFlow, language: 'mermaid', fallback: createElement('div', { 'data-classic-fallback': 'yes' }) }))
  assert.ok(prHtml.includes('data-aiui-visual="ready"') && prHtml.includes('aria-roledescription="flowchart"') && prHtml.includes('Open pull request') && prHtml.includes('Review changes') && prHtml.includes('Classic'))

  // 3b. Ampersands inside node labels (film.praison.ai regression) & new Mermaid types (pie, gantt, RL, alt frame)
  const filmFlow = `flowchart LR
  A["1. Create Project<br/>aifilm new hello"] --> B["2. Edit film.yaml<br/>Title · Cast · Style"]
  B --> C["3. Render MP4<br/>aifilm render"]
  C --> D["4. Revise Fast<br/>Change 1 line & re-render"]`
  const filmHtml = renderToStaticMarkup(createElement(VisualDiagram, { content: filmFlow, language: 'mermaid', fallback: createElement('div', { 'data-classic-fallback': 'yes' }) }))
  assert.ok(filmHtml.includes('data-aiui-visual="ready"') && filmHtml.includes('Change 1 line &amp; re-render') && !filmHtml.includes('data-classic-fallback'))

  for (const upgraded of [
    'gantt\n  title Release\n  section Build\n  Ship :a1, 2026-11-28, 3d',
    'pie title Mix\n  "Docs" : 60\n  "Blog" : 40',
    'flowchart RL\n  A --> B',
    'flowchart LR\n  A <--|pull| B',
    'sequenceDiagram\n  A->>B: Request\n  alt ok\n    B-->>A: 200\n  end',
  ]) {
    assert.ok(mermaidToDiagram(upgraded) !== null, `expected upgrade for: ${upgraded}`)
  }

  // 4. Unsupported, opted-out, and truncated streaming fences fall back verbatim
  const fallbacks = [
    '%% visual: off\nflowchart LR\n  A --> B',
    '%% diagram: off\nflowchart LR\n  A --> B',
    'flowchart LR\n  A --x B',
    'flowchart LR\n  A -->',
    'flowchart LR\n  subgraph Open\n    A --> B',
    'sequenceDiagram\n  alt unclosed\n    A->>B: hi',
  ]
  for (const src of fallbacks) {
    assert.equal(mermaidToDiagram(src), null)
    const fbHtml = renderToStaticMarkup(
      createElement(VisualDiagram, {
        content: src,
        language: 'mermaid',
        fallback: createElement('pre', { 'data-classic-fallback': 'yes' }, src),
      }),
    )
    assert.ok(fbHtml.includes('data-classic-fallback="yes"'), `fallback required for: ${src}`)
  }

  // 5. Streaming Mermaid fence must not prematurely replace fallback
  const streamingFb = renderToStaticMarkup(
    createElement(VisualDiagram, {
      content: prFlow,
      language: 'mermaid',
      streaming: true,
      fallback: createElement('pre', { 'data-classic-fallback': 'streaming' }, prFlow),
    }),
  )
  assert.ok(streamingFb.includes('data-classic-fallback="streaming"'))

  // 6. Frame modes (card/minimal/none) and attribution opt-out
  const minHtml = renderToStaticMarkup(
    createElement(VisualDiagram, { content: '%% diagram: frame=minimal\nflowchart LR\n  A[Start] --> B[End]' }),
  )
  assert.ok(minHtml.includes('data-frame="minimal"') && minHtml.includes('aiui-visual-bar-floating') && minHtml.includes('https://diagram.praison.ai'))

  const noneHtml = renderToStaticMarkup(
    createElement(VisualDiagram, { content: '%% diagram: frame=none\nflowchart LR\n  A[Start] --> B[End]' }),
  )
  assert.ok(noneHtml.includes('data-frame="none"') && !noneHtml.includes('aiui-visual-bar') && !noneHtml.includes('https://diagram.praison.ai'))

  const noAttrHtml = renderToStaticMarkup(
    createElement(VisualDiagram, { content: '%% diagram: attribution=false\nflowchart LR\n  A[Start] --> B[End]' }),
  )
  assert.ok(noAttrHtml.includes('data-frame="card"') && !noAttrHtml.includes('https://diagram.praison.ai'))

  // 7. Compound subgraphs: subgraph-ID edges, per-subgraph direction TB, transparent subgraphs, and non-overlapping sibling boxes
  const compoundSrc = `flowchart LR
    subgraph Team["AgentTeam"]
      direction TB
      A1[Agent 1] --> A2[Agent 2]
      A2 --> A3[Agent 3]
    end
    Input[Input] --> Team
    Team --> Output[Output]`
  const compoundSpec = mermaidToDiagram(compoundSrc) as { nodes?: Array<{ id: string }> } | null
  assert.ok(compoundSpec && Array.isArray(compoundSpec.nodes) && !compoundSpec.nodes.some((n) => n.id === 'Team'), 'Team subgraph must not spawn a phantom node')
  const compoundHtml = renderToStaticMarkup(createElement(VisualDiagram, { content: compoundSrc, language: 'mermaid' }))
  assert.ok(compoundHtml.includes('data-aiui-visual="ready"') && compoundHtml.includes('Agent 1') && compoundHtml.includes('AGENTTEAM'))
})
