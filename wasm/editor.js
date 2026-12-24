function localTime(iso) {
  const date = new Date(iso);
  if (Number.isNaN(+date)) return '';
  return new Date(+date - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
}

function parseUrl(value) {
  try {
    const url = new URL(value.trim());
    if (!['http:', 'https:'].includes(url.protocol)) return 'protocol';
    return url.username || url.password ? 'credentials' : 'ok';
  } catch { return 'invalid'; }
}

// The controller executes browser effects. Only the Wasm reducer edits a draft.
export function editorController({ path, request, mutate, draw, saved, catalog, openDraft }) {
  const [base, query] = path.split('?');
  const [, , machine, service] = base.split('/');
  const session = openDraft();
  let draft, comparison, page = {}, closed = false;

  function dispatch(edit, fields = {}) {
    if (closed) return;
    const result = session.dispatch({ edit, icons: catalog.list, catalogError: catalog.error, ...fields });
    draft = result.draft;
    if (!draft) page = result;
    return result;
  }

  async function configuration(machineId, serviceId) {
    const { machines, revision, writable, read_only_reason, defaults, sources } = await request('config');
    const entries = Object.entries(machines);
    const raw = serviceId && machines[machineId]?.services?.[serviceId];
    const urls = Object.values(raw?.checks ?? {}).map(c => c.url).filter(Boolean);
    return { raw: JSON.stringify(raw), urls: Object.fromEntries(urls.map(u => [u, parseUrl(u)])),
      config: { revision, writable, read_only_reason, defaults, sources,
        machines: Object.fromEntries(entries.map(([id, m]) => [id, Object.keys(m.services)])),
        names: Object.fromEntries(entries.map(([id, m]) => [id, m.name])) } };
  }

  function reset(data) {
    dispatch('load', { machine: service ? machine : new URLSearchParams(query).get('machine') ?? '', service,
      config: data.config, raw: service ? data.raw : undefined, urls: service ? data.urls : {} });
    comparison = undefined;
  }

  async function load() {
    try {
      reset(await configuration(machine, service));
    } catch (error) { draft = undefined; page = { error: error.message }; }
    draw(true);
  }

  function view() {
    if (!draft) return page;
    const maintenance = draft.service.maintenance.map(w => ({ ...w, start: localTime(w.start), end: localTime(w.end) }));
    return { draft: { ...draft, revision: draft.revision.slice(0, 12), service: { ...draft.service, maintenance } } };
  }

  function input({ name, value, type, checked }) {
    if (!draft || draft.saving || !name) return;
    if (type === 'datetime-local' && value) value = new Date(value).toISOString().replace('.000Z', 'Z');
    dispatch('input', { name, value, checked, urls: name.endsWith('.url') ? { [value]: parseUrl(value) } : {} });
    draw();
  }

  async function testChecks(edit, index) {
    const at = Date.now();
    const { probes: checks } = dispatch(edit, { index, at });
    const keys = Object.keys(checks);
    draw();
    try {
      const { results } = await mutate('draft/test', { checks });
      dispatch('results', { keys, at, results });
    } catch (error) { dispatch('results', { keys, at, error: error.message }); }
    draw();
  }

  async function compare() {
    try {
      comparison = await configuration(draft.machineId, draft.serviceId);
      dispatch('compare', comparison);
    } catch (error) { dispatch('compare', { error: error.message }); }
    draw();
    document.querySelector('.editor .notice')?.scrollIntoView({ block: 'center' });
  }

  async function save(paused) {
    if (!draft || draft.saving || draft.uploading || draft.conflict) return;
    let frame = dispatch('save', { checked: paused });
    if (!frame.save) {
      draw();
      const invalid = document.querySelector('.editor [aria-invalid=true]');
      if (invalid?.closest('details')) invalid.closest('details').open = true;
      invalid?.focus();
      return;
    }
    draw();
    try {
      while (frame.save) {
        const { path, body, next } = frame.save;
        const result = await mutate(path, body, 'PUT');
        frame = dispatch(next, { revision: result.revision });
        if (frame.destination) saved(frame.destination, result.message || 'Saved.');
      }
    } catch (error) {
      if (dispatch('failed', { status: error.status, error: error.message }).compare) await compare();
    } finally { draw(); }
  }

  async function uploadIcon(file) {
    if (!file || draft.saving || draft.uploading) return;
    dispatch('upload', { kind: file.type, size: file.size });
    draw();
    if (!draft.uploading) return;
    try {
      const body = new FormData();
      body.append('file', file);
      const { id, url } = await mutate('icons', body);
      catalog.add({ id, url, name: 'Uploaded icon' });
      dispatch('uploaded', { id });
    } catch (error) { dispatch('upload-failed', { error: error.message }); }
    draw();
  }

  async function click({ edit, index = 0, header = 0, kind, id }) {
    if (draft?.saving) return;
    switch (edit) {
      case 'retry': return load();
      case 'test': case 'test-all': return testChecks(edit, Number(index));
      case 'add-window': {
        const start = new Date(Date.now() + 3600000);
        start.setMinutes(0, 0, 0);
        dispatch(edit, { start: start.toISOString(), end: new Date(+start + 3600000).toISOString() });
        break;
      }
      case 'copy':
        try { await navigator.clipboard.writeText(draft.yaml); dispatch('copied'); }
        catch { dispatch('failed', { error: 'Clipboard unavailable. Select the YAML or download it instead.' }); }
        break;
      case 'download': {
        const a = document.createElement('a');
        a.href = URL.createObjectURL(new Blob([draft.yaml], { type: 'application/yaml' }));
        a.download = `${draft.serviceId || 'service'}.yaml`;
        a.click();
        URL.revokeObjectURL(a.href);
        break;
      }
      case 'compare': return compare();
      case 'discard':
        if (!draft.canRetry || !confirm('Discard your edits and load the latest saved version?')) return;
        reset(comparison);
        return draw(true);
      default:
        dispatch(edit, { index: Number(index), header: Number(header), kind, id });
    }
    draw();
  }

  return { load, view, input, uploadIcon, click, save, dirty: () => !!draft?.dirty, saving: () => !!draft?.saving,
    catalogChanged() { if (draft) dispatch('catalog'); },
    close() { closed = true; session.close(); } };
}
