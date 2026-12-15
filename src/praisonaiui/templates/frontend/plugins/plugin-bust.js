/**
 * Build-stamped URLs for plugin ES modules. View modules load with ?v= but
 * their static `import './x.js'` siblings do not — use this for those imports.
 */
export function pluginBuildStamp() {
  if (typeof window !== 'undefined' && window.__AIUI_BUILD__ != null) {
    return String(window.__AIUI_BUILD__);
  }
  try {
    return new URL(import.meta.url).searchParams.get('v') || '';
  } catch (_) {
    return '';
  }
}

export function pluginModuleUrl(relativeToPluginsRoot) {
  const rel = String(relativeToPluginsRoot || '')
    .replace(/^\.\//, '')
    .replace(/^\/plugins\//, '');
  const v = pluginBuildStamp();
  return v
    ? `/plugins/${rel}?v=${encodeURIComponent(v)}`
    : `/plugins/${rel}`;
}