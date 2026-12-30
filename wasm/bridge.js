// Blood exports each byte slice as (pointer, length). Allocation or rendering
// can grow memory, invalidating any earlier typed array views.
export function dashboard({ exports: wasm }) {
  wasm.__wasm_call_ctors();
  const encoder = new TextEncoder();
  const decoder = new TextDecoder();
  const capacities = new Map();
  function allocate(size) {
    const ptr = wasm.blood_alloc(size, 16) >>> 0;
    if (!ptr) throw new Error('Insufficient dashboard memory');
    return ptr;
  }
  function invoke(fn, args, value, read) {
    const bytes = encoder.encode(JSON.stringify(value));
    const input = allocate(bytes.length);
    try {
      new Uint8Array(wasm.memory.buffer, input, bytes.length).set(bytes);
      for (let size = capacities.get(fn) ?? 65536; ;) {
        const output = allocate(size);
        let length;
        try {
          length = fn(...args, input, bytes.length, output, size);
          if (length <= 0) throw new Error('Invalid dashboard data');
          if (length <= size) return read(new Uint8Array(wasm.memory.buffer, output, length));
        } finally {
          wasm.blood_free(output, size);
        }
        size = length * 2;
        capacities.set(fn, size);
      }
    } finally {
      wasm.blood_free(input, bytes.length);
    }
  }

  function openDraft() {
    let ptr = 0, length = 0;
    function close() {
      if (length) wasm.blood_free(ptr, length);
      ptr = length = 0;
    }
    function dispatch(action) {
      return invoke(wasm.reduce_draft, [ptr, length], action, bytes => {
        const split = bytes.indexOf(10);
        if (split <= 0) throw new Error('Invalid state response');
        const result = JSON.parse(decoder.decode(bytes.subarray(split + 1)));
        const source = bytes.byteOffset;
        const next = allocate(split);
        close();
        length = split;
        ptr = next;
        new Uint8Array(wasm.memory.buffer).copyWithin(ptr, source, source + length);
        return result;
      });
    }
    return { dispatch, close };
  }
  function openDashboard() {
    let handle = wasm.open_dashboard();
    return {
      dispatch(action) {
        if (!handle) throw new Error('Dashboard closed');
        return invoke(wasm.reduce_dashboard, [handle], action, bytes => JSON.parse(decoder.decode(bytes)));
      },
      close() {
        if (handle) wasm.close_dashboard(handle);
        handle = 0n;
      },
    };
  }
  return { render: view => invoke(wasm.render, [], view, bytes => decoder.decode(bytes)), openDraft, openDashboard };
}

const times = new Set(['generated_at', 'started_at', 'last_checked', 'silenced_until', 'opened_at',
  'resolved_at', 'acknowledged_at', 'at', 'hour']);

export function parse(text) {
  return JSON.parse(text, (key, value) => times.has(key) ? Date.parse(value) || 0 : value);
}
