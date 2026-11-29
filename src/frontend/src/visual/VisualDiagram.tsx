/**
 * Lazy interactive animated diagram viewer for ```diagram / ```visual / ```praisonai-visual
 * and supported ```mermaid fences.
 * Consumes the shared `aidiagram` package (parser, Mermaid importer, 8 layouts, SVG export).
 * Pure React JSX SVG (zero dangerouslySetInnerHTML, R9), inline 14px SVG glyphs (DESIGN.md).
 */
import { useEffect, useMemo, useRef, useState, type CSSProperties, type JSX, type KeyboardEvent, type ReactNode } from 'react'
import { compileDiagram, parseDiagramSpec, sceneToSvg, type SceneEdge, type SceneModel, type SceneNode, type SceneShape } from 'aidiagram-js'
import { EXTERNAL_LINK_REL, isExternalHref } from '@/markdown/urlPolicy'
import { useThemeKey } from '@/markdown/themeStore'
import './visual.css'

const PLAY_INTERVAL_MS = 2200
const ATTRIBUTION_URL = 'https://diagram.praison.ai'
const ATTRIBUTION_TEXT = 'PraisonAI Diagram'
const ICONS = {
  play: 'M6 4l14 8-14 8V4z',
  pause: 'M6 4h4v16H6zM14 4h4v16h-4z',
  prev: 'M15 18l-6-6 6-6',
  next: 'M9 18l6-6-6-6',
  reset: 'M3 12a9 9 0 1 0 3-6.7L3 8M3 3v5h5',
  copy: 'M9 9h10v10H9zM5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1',
  check: 'M20 6L9 17l-5-5',
  download: 'M12 3v12m0 0l-4-4m4 4l4-4M4 19h16',
  expand: 'M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7',
  close: 'M18 6L6 18M6 6l12 12',
} as const

function Icon({ d }: { d: string }) {
  return (
    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={d} />
    </svg>
  )
}

const isDarkDocument = () => typeof document !== 'undefined' && document.documentElement.classList.contains('dark')

function downloadText(filename: string, text: string, mime: string) {
  if (typeof document === 'undefined' || typeof URL === 'undefined') return
  const blob = new Blob([text], { type: mime })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url; a.download = filename; a.click()
  setTimeout(() => URL.revokeObjectURL(url), 500)
}

function downloadPngFromSvg(filename: string, svgString: string, width: number, height: number) {
  if (typeof document === 'undefined' || typeof URL === 'undefined' || typeof Image === 'undefined') return
  const img = new Image()
  const url = URL.createObjectURL(new Blob([svgString], { type: 'image/svg+xml;charset=utf-8' }))
  img.onload = () => {
    const scale = 2
    const canvas = document.createElement('canvas')
    canvas.width = Math.round(width * scale)
    canvas.height = Math.round(height * scale)
    const ctx = canvas.getContext('2d')
    if (ctx) {
      ctx.scale(scale, scale)
      ctx.drawImage(img, 0, 0, width, height)
      canvas.toBlob((blob) => {
        if (!blob) return
        const pngUrl = URL.createObjectURL(blob)
        const a = document.createElement('a')
        a.href = pngUrl; a.download = filename; a.click()
        setTimeout(() => URL.revokeObjectURL(pngUrl), 500)
      }, 'image/png')
    }
    URL.revokeObjectURL(url)
  }
  img.onerror = () => URL.revokeObjectURL(url)
  img.src = url
}

function renderShape(sh: SceneShape, key: number, glowCount?: number, spinCenter?: { cx: number; cy: number }): JSX.Element {
  const delayStyle: CSSProperties | undefined =
    'delayIndex' in sh && sh.delayIndex !== undefined && glowCount
      ? { animationDelay: `${((glowCount - 1 - sh.delayIndex) * 9.0 * 0.144).toFixed(1)}s` }
      : undefined
  if (sh.kind === 'rect') return <rect key={key} className={sh.cls} x={sh.x} y={sh.y} width={sh.w} height={sh.h} rx={sh.rx} style={delayStyle} />
  if (sh.kind === 'circle') {
    const circle = <circle className={sh.cls} cx={sh.cx} cy={sh.cy} r={sh.r} style={delayStyle} />
    const spinRev = 'spinReverse' in sh && Boolean((sh as { spinReverse?: boolean }).spinReverse)
    return sh.spin && spinCenter
      ? <g key={key} className={spinRev ? 'aiui-v-spinR' : 'aiui-v-spin'} style={{ transformOrigin: `${spinCenter.cx}px ${spinCenter.cy}px` }}>{circle}</g>
      : <circle key={key} className={sh.cls} cx={sh.cx} cy={sh.cy} r={sh.r} style={delayStyle} />
  }
  if (sh.kind === 'path') {
    const isBackPkt = sh.cls === 'back' || sh.cls === 'backR' || sh.cls === 'backBi'
    const isBi = sh.cls === 'flowBi' || sh.cls === 'backBi' || Boolean(sh.bidirectional)
    if (sh.cls === 'flow' || sh.cls === 'flowR' || sh.cls === 'flowBi' || sh.cls === 'back' || sh.cls === 'backR' || sh.cls === 'backBi') {
      const isRev = sh.cls === 'flowR' || sh.cls === 'backR'
      const dur = isBackPkt ? '2.2s' : '1.7s'
      const pktCls = isBackPkt ? 'aiui-v-packet back' : 'aiui-v-packet'
      return (
        <g key={key}>
          <path className={sh.cls} d={sh.d} />
          <circle r={3.4} className={pktCls}>
            <animateMotion dur={dur} repeatCount="indefinite" path={sh.d} keyPoints={isRev ? '1;0' : '0;1'} keyTimes="0;1" calcMode="linear" />
          </circle>
          {isBi && (
            <circle r={3.4} className={pktCls}>
              <animateMotion dur={dur} begin="-0.85s" repeatCount="indefinite" path={sh.d} keyPoints={isRev ? '0;1' : '1;0'} keyTimes="0;1" calcMode="linear" />
            </circle>
          )}
        </g>
      )
    }
    return <path key={key} className={sh.cls} d={sh.d} />
  }
  if (sh.kind === 'line') return <line key={key} className={sh.cls} x1={sh.x1} y1={sh.y1} x2={sh.x2} y2={sh.y2} />
  if (sh.kind === 'polygon') return <polygon key={key} className={sh.cls} points={sh.points} data-arrow={sh.arrow} />
  return <text key={key} className={sh.cls} x={sh.x} y={sh.y} textAnchor={sh.anchor} style={sh.fontSize ? { fontSize: `${sh.fontSize}px` } : undefined}>{sh.text}</text>
}

export type FrameMode = 'card' | 'minimal' | 'none'

export default function VisualDiagram({ content, streaming, fallback, frame, attribution }: { content: string; language?: string; streaming?: boolean; fallback?: ReactNode; frame?: FrameMode; attribution?: boolean }): JSX.Element {
  const [useClassic, setUseClassic] = useState(false)
  const compiled = useMemo(() => {
    if (streaming) return { ok: false as const, error: 'Streaming diagram…' }
    const parsed = parseDiagramSpec(content)
    if (!parsed.ok) return { ok: false as const, error: parsed.error }
    try { return { ok: true as const, scene: compileDiagram(parsed.spec) } }
    catch (err) { return { ok: false as const, error: err instanceof Error ? err.message : String(err) } }
  }, [content, streaming])

  if (useClassic && fallback) return <>{fallback}</>

  if (!compiled.ok) {
    if (fallback) return <>{fallback}</>
    if (streaming) {
      return (
        <div data-aiui-visual="streaming" role="status" aria-label="Rendering diagram" className="aiui-visual" style={{ padding: '1.25rem' }}>
          <div className="h-28 w-full animate-pulse rounded-lg bg-fill-3" />
        </div>
      )
    }
    return (
      <div data-aiui-visual="error" role="alert" className="aiui-visual" style={{ padding: '0.85rem 1rem' }}>
        <p className="text-xs font-medium text-destructive">Diagram spec error</p>
        <p className="mt-1 text-xs text-tier-3">{compiled.error}</p>
      </div>
    )
  }
  return <VisualDiagramInner key={content} scene={compiled.scene} rawSource={content} frameProp={frame} attributionProp={attribution} onClassic={fallback ? () => setUseClassic(true) : undefined} />
}

function VisualDiagramInner({ scene, rawSource, frameProp, attributionProp, onClassic }: { scene: SceneModel; rawSource: string; frameProp?: FrameMode; attributionProp?: boolean; onClassic?: () => void }): JSX.Element {
  const totalSteps = scene.stepMode === 'edges' ? scene.edges.length : scene.nodes.length
  const [selectedIdx, setSelectedIdx] = useState<number | null>(null)
  const [hoverNodeId, setHoverNodeId] = useState<string | null>(null)
  const [playing, setPlaying] = useState(false)
  const [zoom, setZoom] = useState(1)
  const [fullscreen, setFullscreen] = useState(false)
  const [copiedKey, setCopiedKey] = useState<string | null>(null)
  const [panning, setPanning] = useState(false)
  const stageRef = useRef<HTMLDivElement>(null)
  const svgRef = useRef<SVGSVGElement>(null)
  const panRef = useRef<{ x: number; y: number; left: number; top: number } | null>(null)
  // Subscribe to document theme flips so custom overrides and exports stay in sync.
  const themeKey = useThemeKey(true)

  useEffect(() => {
    const svg = svgRef.current
    if (!svg || typeof requestAnimationFrame !== 'function') return
    const raf = requestAnimationFrame(() => {
      // beginElementAt keeps each packet's begin offset (e.g. the -0.85s stagger on bidirectional edges); beginElement() would reset it to 0.
      svg.querySelectorAll('animateMotion').forEach((am) => {
        try { (am as unknown as { beginElementAt?: (s: number) => void }).beginElementAt?.(parseFloat(am.getAttribute('begin') ?? '') || 0) } catch { /* noop */ }
      })
    })
    return () => cancelAnimationFrame(raf)
  }, [scene])

  useEffect(() => {
    if (!playing || totalSteps === 0) return
    const t = window.setInterval(() => setSelectedIdx((cur) => (cur === null ? 0 : (cur + 1) % totalSteps)), PLAY_INTERVAL_MS)
    return () => window.clearInterval(t)
  }, [playing, totalSteps])

  useEffect(() => {
    if (!fullscreen) return
    const onKey = (e: globalThis.KeyboardEvent) => { if (e.key === 'Escape') setFullscreen(false) }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [fullscreen])

  const activeNode: SceneNode | null = scene.stepMode === 'nodes' && selectedIdx !== null ? scene.nodes[selectedIdx] ?? null : null
  const activeEdge: SceneEdge | null = scene.stepMode === 'edges' && selectedIdx !== null ? scene.edges[selectedIdx] ?? null : null

  const focus = useMemo(() => {
    const nodeIds = new Set<string>(); const edgeIndices = new Set<number>()
    if (activeEdge) {
      if (Array.isArray(activeEdge.actors)) activeEdge.actors.forEach((id) => nodeIds.add(id))
      nodeIds.add(activeEdge.from); nodeIds.add(activeEdge.to); edgeIndices.add(activeEdge.index)
      return { active: true, nodeIds, edgeIndices }
    }
    const target = activeNode ?? (hoverNodeId ? scene.nodes.find((n) => n.id === hoverNodeId) ?? null : null)
    if (target) {
      nodeIds.add(target.id); target.connectedNodeIds.forEach((id) => nodeIds.add(id)); target.connectedEdgeIndices.forEach((ei) => edgeIndices.add(ei))
      return { active: true, nodeIds, edgeIndices }
    }
    return { active: false, nodeIds, edgeIndices }
  }, [activeEdge, activeNode, hoverNodeId, scene.nodes])

  const grouped = useMemo(() => {
    const bg: SceneShape[] = []; const byEdge = new Map<number, SceneShape[]>(); const byNode = new Map<string, SceneShape[]>()
    for (const sh of scene.shapes) {
      if ('edgeIndex' in sh && sh.edgeIndex !== undefined) { const l = byEdge.get(sh.edgeIndex) ?? []; l.push(sh); byEdge.set(sh.edgeIndex, l) }
      else if ('nodeId' in sh && sh.nodeId !== undefined) { const l = byNode.get(sh.nodeId) ?? []; l.push(sh); byNode.set(sh.nodeId, l) }
      else bg.push(sh)
    }
    return { bg, byEdge, byNode }
  }, [scene.shapes])

  const themeStyle = useMemo<CSSProperties | undefined>(() => {
    void themeKey
    const over = scene.theme?.[isDarkDocument() ? 'dark' : 'light']
    if (!over) return undefined
    const vars: Record<string, string> = {}
    for (const [k, v] of Object.entries(over)) if (v) vars[`--v-${k}`] = v
    return vars as CSSProperties
  }, [scene.theme, themeKey])

  function stepBy(delta: number) {
    if (!totalSteps) return
    setPlaying(false)
    setSelectedIdx((cur) => (cur === null ? (delta > 0 ? 0 : totalSteps - 1) : (cur + delta + totalSteps) % totalSteps))
  }

  function onStageKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    if (e.key === 'ArrowRight') { e.preventDefault(); stepBy(1) }
    else if (e.key === 'ArrowLeft') { e.preventDefault(); stepBy(-1) }
    else if (e.key === 'Home' && totalSteps > 0) { e.preventDefault(); setPlaying(false); setSelectedIdx(0) }
    else if (e.key === 'End' && totalSteps > 0) { e.preventDefault(); setPlaying(false); setSelectedIdx(totalSteps - 1) }
    else if (e.key === 'Escape') { setPlaying(false); setSelectedIdx(null) }
  }

  function copyWithFeedback(key: string, text: string) {
    navigator.clipboard?.writeText(text).then(() => {
      setCopiedKey(key)
      setTimeout(() => setCopiedKey((c) => (c === key ? null : c)), 1400)
    }, () => undefined)
  }

  const slug = (scene.eyebrow || scene.type).toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'diagram'
  const sceneMeta = scene as SceneModel & { frame?: FrameMode; attribution?: boolean }
  const frameMode: FrameMode = fullscreen ? 'card' : (frameProp ?? sceneMeta.frame ?? 'card')
  const showAttribution = attributionProp ?? sceneMeta.attribution ?? (frameMode !== 'none')

  const diagram = (
    <div data-aiui-visual="ready" data-visual-type={scene.type} data-frame={frameMode} data-playing={playing ? 'true' : undefined} data-fullscreen={fullscreen ? 'true' : undefined} className="aiui-visual not-prose" style={themeStyle} onKeyDown={onStageKeyDown}>
      {frameMode !== 'none' && (
        <div className={frameMode === 'minimal' ? 'aiui-visual-bar aiui-visual-bar-floating' : 'aiui-visual-bar'}>
          {frameMode === 'card' && (
            <div className="aiui-visual-title">
              <span className="aiui-visual-kind">{scene.type}</span>
              {scene.eyebrow && <span className="aiui-visual-label" title={scene.label}>{scene.eyebrow}</span>}
            </div>
          )}
          <div className="aiui-visual-actions">
            {totalSteps > 1 && (
              <>
                <button type="button" className="aiui-visual-btn" aria-label={playing ? 'Pause walkthrough' : 'Play walkthrough'} aria-pressed={playing} onClick={() => setPlaying((p) => { if (!p && selectedIdx === null) setSelectedIdx(0); return !p })}>
                  <Icon d={playing ? ICONS.pause : ICONS.play} />{frameMode === 'card' && <span>{playing ? 'Pause' : 'Play'}</span>}
                </button>
                <button type="button" className="aiui-visual-btn" aria-label="Previous step" onClick={() => stepBy(-1)}><Icon d={ICONS.prev} /></button>
                <span className="aiui-visual-step-counter">{selectedIdx !== null ? `${selectedIdx + 1}/${totalSteps}` : `0/${totalSteps}`}</span>
                <button type="button" className="aiui-visual-btn" aria-label="Next step" onClick={() => stepBy(1)}><Icon d={ICONS.next} /></button>
                {selectedIdx !== null && <button type="button" className="aiui-visual-btn" aria-label="Reset selection" onClick={() => { setPlaying(false); setSelectedIdx(null) }}><Icon d={ICONS.reset} /></button>}
                <span className="aiui-visual-sep" aria-hidden="true" />
              </>
            )}
            {frameMode === 'card' && (
              <>
                <button type="button" className="aiui-visual-btn" aria-label="Zoom out" onClick={() => setZoom((z) => Math.max(0.6, Math.round((z - 0.15) * 100) / 100))}>−</button>
                <button type="button" className="aiui-visual-btn" aria-label="Reset zoom" onClick={() => setZoom(1)}>{Math.round(zoom * 100)}%</button>
                <button type="button" className="aiui-visual-btn" aria-label="Zoom in" onClick={() => setZoom((z) => Math.min(2, Math.round((z + 0.15) * 100) / 100))}>+</button>
                <span className="aiui-visual-sep" aria-hidden="true" />
              </>
            )}
            <button type="button" className="aiui-visual-btn" aria-label="Copy diagram source" onClick={() => copyWithFeedback('spec', rawSource)}><Icon d={copiedKey === 'spec' ? ICONS.check : ICONS.copy} /></button>
            <button type="button" className="aiui-visual-btn" aria-label="Download animated SVG" onClick={() => downloadText(`${slug}.svg`, sceneToSvg(scene, isDarkDocument() ? 'dark' : 'light'), 'image/svg+xml')}><Icon d={ICONS.download} />{frameMode === 'card' && <span>SVG</span>}</button>
            {frameMode === 'card' && <button type="button" className="aiui-visual-btn" aria-label="Download 2x PNG" onClick={() => downloadPngFromSvg(`${slug}.png`, sceneToSvg(scene, isDarkDocument() ? 'dark' : 'light'), scene.width, scene.height)}>PNG</button>}
            {onClassic && <button type="button" className="aiui-visual-btn" aria-label="Switch to classic Mermaid view" onClick={onClassic}>Classic</button>}
            <button type="button" className="aiui-visual-btn" aria-label={fullscreen ? 'Exit fullscreen' : 'Fullscreen'} onClick={() => setFullscreen((f) => !f)}><Icon d={fullscreen ? ICONS.close : ICONS.expand} /></button>
          </div>
        </div>
      )}

      <div
        ref={stageRef}
        className="aiui-visual-stage"
        data-panning={panning ? 'true' : undefined}
        onPointerDown={(e) => {
          if (e.button !== 0 || (e.target as Element | null)?.closest?.('[data-interactive="true"]') || !stageRef.current) return
          panRef.current = { x: e.clientX, y: e.clientY, left: stageRef.current.scrollLeft, top: stageRef.current.scrollTop }
          setPanning(true)
          e.currentTarget.setPointerCapture?.(e.pointerId)
        }}
        onPointerMove={(e) => {
          if (!panRef.current || !stageRef.current) return
          stageRef.current.scrollLeft = panRef.current.left - (e.clientX - panRef.current.x)
          stageRef.current.scrollTop = panRef.current.top - (e.clientY - panRef.current.y)
        }}
        onPointerUp={() => { panRef.current = null; setPanning(false) }}
        onPointerCancel={() => { panRef.current = null; setPanning(false) }}
      >
        <div className="aiui-visual-canvas" style={{ width: `${Math.round(zoom * 100)}%`, maxWidth: zoom === 1 ? `${scene.width}px` : undefined }}>
          <svg ref={svgRef} className="aiui-visual-svg" viewBox={`0 0 ${scene.width} ${scene.height}`} role="img" aria-label={scene.label} aria-roledescription={scene.type === 'graph' ? 'flowchart' : scene.type} data-has-focus={focus.active ? 'true' : undefined}>
            {grouped.bg.map((sh, i) => renderShape(sh, i, scene.glowCount, scene.spinCenter))}
            {scene.edges.map((edge) => {
              const shapes = grouped.byEdge.get(edge.index)
              if (!shapes?.length) return null
              const state = !focus.active ? undefined : focus.edgeIndices.has(edge.index) ? 'active' : 'dim'
              const isStep = scene.stepMode === 'edges'
              const edgeAria = edge.kind === 'note'
                ? `Step ${edge.index + 1}: Note ${edge.position === 'over' ? 'over' : `${edge.position} of`} ${(edge.actors ?? [edge.from]).join(', ')}: ${edge.label ?? ''}`.trim()
                : `Step ${edge.index + 1}: ${edge.from} ${edge.bidirectional ? 'and' : 'to'} ${edge.to} ${edge.label ?? ''}`.trim()
              return (
                <g key={`edge-${edge.index}`} data-edge-index={edge.index} data-edge-kind={edge.kind ?? 'edge'} data-bidirectional={edge.bidirectional ? 'true' : undefined} data-state={state} data-interactive={isStep ? 'true' : undefined} tabIndex={isStep ? 0 : undefined} role={isStep ? 'button' : undefined} aria-label={isStep ? edgeAria : undefined} aria-pressed={isStep ? selectedIdx === edge.index : undefined} onClick={isStep ? () => { setPlaying(false); setSelectedIdx((c) => (c === edge.index ? null : edge.index)) } : undefined} onKeyDown={isStep ? (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setPlaying(false); setSelectedIdx((c) => (c === edge.index ? null : edge.index)) } } : undefined}>
                  {shapes.map((sh, i) => renderShape(sh, i, scene.glowCount, scene.spinCenter))}
                </g>
              )
            })}
            {scene.nodes.map((node) => {
              const shapes = grouped.byNode.get(node.id)
              if (!shapes?.length) return null
              const state = !focus.active ? undefined : focus.nodeIds.has(node.id) ? 'active' : 'dim'
              return (
                <g key={`node-${node.id}`} data-node-id={node.id} data-state={state} data-interactive="true" tabIndex={0} role="button" aria-label={`${node.title}${node.note ? `: ${node.note}` : ''}`} aria-pressed={scene.stepMode === 'nodes' && selectedIdx === node.index} onMouseEnter={() => setHoverNodeId(node.id)} onMouseLeave={() => setHoverNodeId((c) => (c === node.id ? null : c))} onClick={() => { setPlaying(false); if (scene.stepMode === 'nodes') setSelectedIdx((c) => (c === node.index ? null : node.index)); else { const first = scene.edges.findIndex((ed) => ed.from === node.id || ed.to === node.id || ed.actors?.includes(node.id)); if (first >= 0) setSelectedIdx(first) } }} onKeyDown={(e) => { if ((e.key === 'Enter' || e.key === ' ') && scene.stepMode === 'nodes') { e.preventDefault(); setPlaying(false); setSelectedIdx((c) => (c === node.index ? null : node.index)) } }}>
                  {shapes.map((sh, i) => renderShape(sh, i, scene.glowCount, scene.spinCenter))}
                </g>
              )
            })}
          </svg>
        </div>
      </div>

      {(activeNode || activeEdge) && (
        <div className="aiui-visual-inspector" data-aiui-visual-inspector="open">
          <div className="aiui-visual-inspector-head">
            <span className="aiui-visual-inspector-title">
              {activeNode
                ? `${String(activeNode.index + 1).padStart(2, '0')} · ${activeNode.title}`
                : activeEdge!.kind === 'note'
                  ? `Step ${String(activeEdge!.index + 1).padStart(2, '0')} · Note ${activeEdge!.position === 'over' ? 'over' : `${activeEdge!.position} of`} ${(activeEdge!.actors ?? [activeEdge!.from]).join(', ')}`
                  : `Step ${String(activeEdge!.index + 1).padStart(2, '0')} · ${activeEdge!.from} ${activeEdge!.bidirectional ? '↔' : '→'} ${activeEdge!.to}${activeEdge!.label ? `: ${activeEdge!.label}` : ''}`}
            </span>
            <button type="button" className="aiui-visual-btn" aria-label="Close inspector" onClick={() => { setPlaying(false); setSelectedIdx(null) }}><Icon d={ICONS.close} /></button>
          </div>
          {(activeNode?.description || activeEdge?.description || activeNode?.note) && (
            <p className="aiui-visual-inspector-desc">{activeNode?.description ?? activeEdge?.description ?? activeNode?.note}</p>
          )}
          {activeNode?.detail && <p className="aiui-visual-inspector-desc"><code>{activeNode.detail}</code></p>}
          {(activeNode?.code || activeEdge?.code) && (
            <div className="aiui-visual-inspector-code">
              <pre><code>{activeNode?.code ?? activeEdge?.code}</code></pre>
              <button type="button" className="aiui-visual-btn" aria-label="Copy snippet" onClick={() => copyWithFeedback('code', activeNode?.code ?? activeEdge?.code ?? '')}><Icon d={copiedKey === 'code' ? ICONS.check : ICONS.copy} /></button>
            </div>
          )}
          {activeNode?.href && (
            <a className="aiui-visual-link" href={activeNode.href} target={isExternalHref(activeNode.href) ? '_blank' : undefined} rel={isExternalHref(activeNode.href) ? EXTERNAL_LINK_REL : undefined} onClick={(e) => {
              if (isExternalHref(activeNode.href!) || activeNode.href!.startsWith('#') || e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return
              e.preventDefault(); window.history.pushState({ path: activeNode.href }, '', activeNode.href); window.dispatchEvent(new CustomEvent('aiui:navigate', { detail: { path: activeNode.href } }))
            }}>Open reference →</a>
          )}
        </div>
      )}

      {!activeNode && !activeEdge && totalSteps > 0 && frameMode === 'card' && (
        <div className="aiui-visual-hint">
          <span>Click any element to inspect · Use Play or ← / → to step through</span>
          <span className="aiui-visual-meta">
            <span>{scene.nodes.length} nodes{scene.edges.length > 0 ? ` · ${scene.edges.length} flows` : ''}</span>
            {showAttribution && (
              <>
                <span aria-hidden="true">·</span>
                <a className="aiui-visual-attr" href={ATTRIBUTION_URL} target="_blank" rel={EXTERNAL_LINK_REL}>{ATTRIBUTION_TEXT}</a>
              </>
            )}
          </span>
        </div>
      )}

      {showAttribution && frameMode !== 'card' && (
        <a className="aiui-visual-attr aiui-visual-attr-corner" href={ATTRIBUTION_URL} target="_blank" rel={EXTERNAL_LINK_REL}>{ATTRIBUTION_TEXT}</a>
      )}
    </div>
  )

  return fullscreen ? <><div className="aiui-visual-scrim" onClick={() => setFullscreen(false)} />{diagram}</> : diagram
}
