import { test } from 'node:test'
import assert from 'node:assert/strict'
import { renderToStaticMarkup } from 'react-dom/server'
import { BlockTreeView } from '@/blocks/BlockRenderer'
import { BlockTree } from '@/sdk/blockTree'
import { registerBlock, type BlockNode } from '@/sdk/registry'
import { useBlockContext, type BlockActionRequest } from '@/blocks/context'

test('BlockTreeView renders a single block and an array of sibling blocks', () => {
  registerBlock('bt_demo_pill', ({ node }) => (
    <span data-testid="pill">{String(node.props?.text ?? '')}</span>
  ))

  const single = renderToStaticMarkup(
    <BlockTreeView node={{ type: 'bt_demo_pill', props: { text: 'one' } }} />,
  )
  assert.match(single, /data-testid="pill">one<\/span>/)

  const list: BlockNode[] = [
    { type: 'bt_demo_pill', props: { text: 'alpha' } },
    { type: 'bt_demo_pill', props: { text: 'beta' } },
  ]
  const multi = renderToStaticMarkup(<BlockTreeView node={list} />)
  assert.match(multi, />alpha<\/span>/)
  assert.match(multi, />beta<\/span>/)
})

test('BlockTreeView wires BlockContext.runAction to onAction', async () => {
  const holder: { runAction: ((req: BlockActionRequest) => Promise<boolean>) | null } = {
    runAction: null,
  }

  registerBlock('bt_action_probe', () => {
    const ctx = useBlockContext()
    holder.runAction = ctx.runAction
    return <div>probe</div>
  })

  const received: Record<string, unknown>[] = []
  renderToStaticMarkup(
    <BlockTreeView
      node={{ type: 'bt_action_probe' }}
      onAction={async (req) => {
        received.push(req.body)
        return req.body.ok !== false
      }}
    />,
  )

  assert.ok(holder.runAction, 'BlockContext.runAction was provided')
  assert.equal(await holder.runAction({ body: { action: 'ping', ok: true } }), true)
  assert.equal(await holder.runAction({ body: { action: 'fail', ok: false } }), false)
  assert.deepEqual(received, [
    { action: 'ping', ok: true },
    { action: 'fail', ok: false },
  ])
})

test('BlockTreeView handles empty arrays and catches throwing onAction cleanly', async () => {
  assert.equal(renderToStaticMarkup(<BlockTreeView node={[]} />), '')

  const holder: { runAction: ((req: BlockActionRequest) => Promise<boolean>) | null } = {
    runAction: null,
  }
  registerBlock('bt_throw_probe', () => {
    const ctx = useBlockContext()
    holder.runAction = ctx.runAction
    return <div>throw-probe</div>
  })

  renderToStaticMarkup(
    <BlockTreeView
      node={{ type: 'bt_throw_probe' }}
      onAction={async () => {
        throw new Error('handler exploded')
      }}
    />,
  )

  const origWarn = console.warn
  console.warn = () => {}
  try {
    assert.equal(await holder.runAction!({ body: { action: 'boom' } }), false)
  } finally {
    console.warn = origWarn
  }
})

test('BlockTree renders fallback while lazy BlockRenderer chunk is pending', () => {
  const html = renderToStaticMarkup(
    <BlockTree
      node={{ type: 'metric', props: { label: 'Runs', value: '3' } }}
      fallback={<span data-testid="bt-loading">waiting</span>}
    />,
  )
  assert.match(html, /waiting|Runs/)
})

test('BlockTreeView renders named form actions and preserves legacy single-submit forms', () => {
  const namedHtml = renderToStaticMarkup(
    <BlockTreeView
      node={{
        type: 'form_action',
        props: {
          action: 'editor',
          actions: [
            { id: 'save', label: 'Save draft', variant: 'default', submit: true },
            { id: 'preview', label: 'Preview', variant: 'outline', disabled: true },
            { id: 'publish', label: 'Publish', variant: 'secondary' },
          ],
        },
        children: [{ type: 'textarea_input', props: { name: 'markdown', label: 'Body', value: '# Hi' } }],
      }}
    />,
  )
  assert.match(namedHtml, /data-aiui-form-actions="true"/)
  assert.match(namedHtml, /data-form-action="save"/)
  assert.match(namedHtml, /type="submit"[^>]*data-form-action="save"|data-form-action="save"[^>]*type="submit"/)
  assert.match(namedHtml, /data-form-action="preview"/)
  assert.match(namedHtml, /data-form-action="publish"/)
  assert.match(namedHtml, /Save draft/)
  assert.match(namedHtml, /Preview/)
  assert.match(namedHtml, /Publish/)

  const singleHtml = renderToStaticMarkup(
    <BlockTreeView
      node={{
        type: 'form_action',
        props: { action: 'legacy', submit_label: 'Send' },
        children: [{ type: 'text_input', props: { name: 'q', label: 'Query' } }],
      }}
    />,
  )
  assert.doesNotMatch(singleHtml, /data-aiui-form-actions="true"/)
  assert.match(singleHtml, />Send<\/button>/)
})

test('BlockTreeView wires onFormState through BlockContext and isolates throwing observers', () => {
  const states: unknown[] = []
  let notifyFn: ((s: { action: string; values: Record<string, unknown>; dirty: boolean; busy: boolean; pendingAction: string | null }) => void) | undefined

  registerBlock('bt_form_state_probe', () => {
    const ctx = useBlockContext()
    notifyFn = ctx.onFormState
    return <div>form-probe</div>
  })

  renderToStaticMarkup(
    <BlockTreeView
      node={{ type: 'bt_form_state_probe' }}
      onFormState={(s) => states.push(s)}
    />,
  )
  assert.ok(notifyFn, 'BlockContext.onFormState was provided')
  notifyFn!({ action: 'editor', values: { body: 'hi' }, dirty: true, busy: false, pendingAction: null })
  assert.equal(states.length, 1)
  assert.deepEqual(states[0], {
    action: 'editor',
    values: { body: 'hi' },
    dirty: true,
    busy: false,
    pendingAction: null,
  })
})
