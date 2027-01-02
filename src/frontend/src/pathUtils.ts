/** Canonical docs path: no trailing slash except root. */
export function normalizeDocPath(path: string): string {
    const cleaned = (path || '/').replace(/\/+$/, '')
    return cleaned || '/'
}

/** Normalise an internal docs href for SEO-friendly crawlable links. */
export function normalizeDocHref(href: string): string {
    if (!href || href.startsWith('#')) return href
    try {
        const url = new URL(href, window.location.origin)
        if (url.origin !== window.location.origin) return href
        let pathname = url.pathname.replace(/\.(?:source\.md|mdx?|html)$/i, '')
        pathname = normalizeDocPath(pathname)
        if (pathname === '/docs/index' || pathname === '/docs') pathname = '/'
        return pathname + url.search + url.hash
    } catch {
        return href
    }
}

export function isInternalDocHref(href?: string): boolean {
    if (!href || href.startsWith('#')) return false
    if (href.startsWith('/docs')) return true
    try {
        const url = new URL(href, window.location.origin)
        return url.origin === window.location.origin && url.pathname.startsWith('/docs')
    } catch {
        return false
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
