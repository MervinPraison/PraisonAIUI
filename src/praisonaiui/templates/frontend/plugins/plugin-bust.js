/** Build-stamped URLs for modules imported by a legacy plugin view. */
export function pluginModuleUrl(relativePath, importerUrl) {
  const url = new URL(relativePath, importerUrl);
  const stamp = globalThis.window?.__AIUI_BUILD__
    ?? new URL(importerUrl).searchParams.get('v');
  if (stamp != null) url.searchParams.set('v', String(stamp));
  return url.href;
}
