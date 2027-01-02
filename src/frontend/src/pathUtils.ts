import { stripBase, withBase } from './lib/url'

/** Canonical docs path: no trailing slash except root. */
export function normalizeDocPath(path: string): string {
    const cleaned = (path || '/').replace(/\/+$/, '')
    return cleaned || '/'
}

/** Normalise an internal docs href for SEO-friendly crawlable links. */
export function normalizeDocHref(href: string): string {
    if (!href || href.startsWith('#')) return href
    try {
        const origin = typeof window === 'undefined' ? 'https://aiui.local' : window.location.origin
        const url = new URL(href, origin)
        if (url.origin !== origin) return href
        let appPath = stripBase(url.pathname).replace(/\.(?:source\.md|mdx?|html)$/i, '')
        appPath = normalizeDocPath(appPath)
        if (appPath === '/docs/index' || appPath === '/docs') appPath = '/'
        else if (appPath.endsWith('/index')) appPath = appPath.slice(0, -'/index'.length) || '/'
        return withBase(appPath) + url.search + url.hash
    } catch {
        return href
    }
}

export function isInternalDocHref(href?: string): boolean {
    if (!href || href.startsWith('#')) return false
    try {
        const origin = typeof window === 'undefined' ? 'https://aiui.local' : window.location.origin
        const url = new URL(href, origin)
        return url.origin === origin && stripBase(url.pathname).startsWith('/docs')
    } catch {
        return stripBase(href).startsWith('/docs')
    }
}

/** Map a docs URL path to its agent-ready markdown (leading slash, .md suffix), what an assistant reads. */
export function docPathToMarkdown(path: string): string {
    const normalized = normalizeDocPath(path)
    if (normalized === '/') {
        return '/docs/index.md'
    }
    return `${normalized}.md`
}

/** The page source the docs renderer draws, published beside the agent-ready .md (`aiui build`). */
export function docPathToSource(path: string): string {
    return docPathToMarkdown(path).replace(/\.md$/, '.source.md')
}
