// Frontend hydration SEO: canonical docs links, editorial rel without nofollow,
// H1 uniqueness (Setext/HTML & DocsHome), and LCP DocsImage loading order.
import { describe, test } from 'node:test'
import assert from 'node:assert/strict'
import { renderToStaticMarkup } from 'react-dom/server'
import { isInternalDocHref, normalizeDocHref } from '../pathUtils'
import { setBasePathForTests } from '../lib/url'
import { Markdown } from '../markdown/Markdown'
import { withPageHead } from './pageHead'
import { DocsHome } from './DocsHome'
import { DocsImage } from './DocsMedia'

describe('frontend hydration SEO fixes', () => {
    test('normalizes internal docs .md/.html and /docs/index hrefs to canonical routes', () => {
        const prevWindow = globalThis.window
        ;(globalThis as unknown as { window: { location: { origin: string } } }).window = {
            location: { origin: 'https://ui.praison.ai' },
        }
        try {
            assert.equal(normalizeDocHref('/docs/guide/setup.md'), '/docs/guide/setup')
            assert.equal(normalizeDocHref('/docs/guide/setup.source.md#top'), '/docs/guide/setup#top')
            assert.equal(normalizeDocHref('/docs/guide/setup.html?v=1'), '/docs/guide/setup?v=1')
            assert.equal(normalizeDocHref('/docs/index'), '/')
            assert.equal(normalizeDocHref('/docs/index.md'), '/')
            assert.equal(normalizeDocHref('/docs/'), '/')
            assert.equal(normalizeDocHref('/docs/guide/index.html'), '/docs/guide')
            // --base-path /docs preserves the subpath mount instead of rewriting home to '/'
            setBasePathForTests('/docs')
            assert.equal(isInternalDocHref('/docs/'), false)
            assert.equal(normalizeDocHref('/docs/'), '/docs/')
            assert.equal(normalizeDocHref('/docs/docs/guide.md'), '/docs/docs/guide')
        } finally {
            setBasePathForTests(undefined)
            ;(globalThis as unknown as { window: typeof prevWindow }).window = prevWindow
        }
    })

    test('omits nofollow on editorial DocsLink while keeping nofollow on chat PolicyLink', () => {
        const docsHtml = renderToStaticMarkup(<Markdown variant="docs">{'[PraisonAI](https://praison.ai/docs)'}</Markdown>)
        assert.match(docsHtml, /rel="noopener noreferrer"/)
        assert.doesNotMatch(docsHtml, /nofollow/)

        const chatHtml = renderToStaticMarkup(<Markdown variant="chat">{'[External](https://example.com)'}</Markdown>)
        assert.match(chatHtml, /rel="noopener noreferrer nofollow"/)
    })

    test('detects Setext and raw HTML <h1> in withPageHead so no duplicate H1 is added', () => {
        const setext = 'Install Guide\n=============\n\nBody text.'
        assert.equal(withPageHead(setext, { title: 'Install Guide' }), setext)

        const rawHtml = '<h1>Install Guide</h1>\n\nBody text.'
        assert.equal(withPageHead(rawHtml, { title: 'Install Guide' }), rawHtml)

        const inlineCodeH1 = 'Every page should have one `<h1>` tag.'
        assert.equal(withPageHead(inlineCodeH1, { title: 'Headings' }), '# Headings\n\nEvery page should have one `<h1>` tag.')
    })

    test('renders hero.text as <h1> in DocsHome when hero.name is omitted', () => {
        const html = renderToStaticMarkup(
            <DocsHome
                home={{ hero: { text: 'Agent-ready docs' } }}
                homePath="/docs/index"
                onNavigate={() => {}}
            />,
        )
        assert.match(html, /<h1 class="aiui-docs-hero-text">Agent-ready docs<\/h1>/)
    })

    test('preserves explicit loading="eager" on DocsImage through Markdown sanitizer', () => {
        const eager = renderToStaticMarkup(
            <Markdown variant="docs" components={{ img: DocsImage }}>{'<img src="/hero.png" alt="Hero" loading="eager" />'}</Markdown>,
        )
        assert.match(eager, /loading="eager"/)
        assert.doesNotMatch(eager, /loading="lazy"/)

        const def = renderToStaticMarkup(
            <Markdown variant="docs" components={{ img: DocsImage }}>{'![Diagram](/diagram.png)'}</Markdown>,
        )
        assert.match(def, /loading="lazy"/)
    })
})
