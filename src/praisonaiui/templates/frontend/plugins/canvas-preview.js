/**
 * CanvasPreviewComponent — dedicated live A2UI preview panel.
 */
import { pluginModuleUrl } from './plugin-bust.js';

const {
  connectSurfaceWs,
  disconnectSurfaceWs,
  loadSurface,
  registerDefaultSurfaceRenderer,
  renderSurfaceContent,
} = await import(pluginModuleUrl('./surface-utils.js', import.meta.url));

let _mount = null;

export function mountPreview(host, options) {
  if (!host) return;
  unmountPreview();
  const surfaceId = options?.surfaceId || 'main';
  registerDefaultSurfaceRenderer(surfaceId);
  _mount = { host, surfaceId };
  loadSurface(host, surfaceId);
  connectSurfaceWs(host, surfaceId);
}

export function refreshPreview() {
  if (!_mount) return;
  return loadSurface(_mount.host, _mount.surfaceId);
}

export function updatePreviewMessages(messages) {
  if (!_mount) return;
  renderSurfaceContent(_mount.host, _mount.surfaceId, messages || []);
}

export function unmountPreview() {
  disconnectSurfaceWs();
  _mount = null;
}
