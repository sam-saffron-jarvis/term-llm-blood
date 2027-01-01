(async function (code, snapshot, roster, nativeCall, bridged) {
  "use strict";

  // Keep these in sync with code.h. QuickJS has no TextEncoder or OS modules.
  const MAX_CODE = 65536, MAX_STATE = 65536, MAX_OUT = 32768, MAX_PACKET = 131072;
  const MAX_REQUEST = 8192, MAX_REQUEST_DEPTH = 32;
  // Keep this internal name and roster limit in sync with code_bridge_rpc.h.
  const SWARM_CALL = "swarm.run", MAX_ROSTER = 64;
  const AsyncFunction = (async function () {}).constructor;
  const { create, freeze, getPrototypeOf, setPrototypeOf, getOwnPropertyDescriptor, defineProperty } = Object;
  const arrayPrototype = Array.prototype;
  const plainPrototype = Object.prototype;
  const own = Function.prototype.call.bind(plainPrototype.hasOwnProperty);
  const charAt = Function.prototype.call.bind(String.prototype.charCodeAt);
  const includes = Function.prototype.call.bind(String.prototype.includes);
  const { ownKeys, apply } = Reflect;
  const { stringify, parse } = JSON;
  const isArray = Array.isArray;
  const { isFinite, isInteger } = Number;
  const toString = String, SafeError = Error, SafePromise = Promise, SafeSet = Set;
  const setHas = Function.prototype.call.bind(Set.prototype.has);
  const setAdd = Function.prototype.call.bind(Set.prototype.add);
  const setDelete = Function.prototype.call.bind(Set.prototype.delete);
  const promiseResolve = Promise.resolve.bind(Promise);
  const then = Function.prototype.call.bind(Promise.prototype.then);
  const nativeSleep = globalThis.__cm_sleep;
  // Only the bounded, injected wrapper should be callable by the guest.
  Reflect.deleteProperty(globalThis, "__cm_sleep");

  const tools = create(null);
  const descriptions = create(null);
  const writes = create(null);
  let output = "", outputBytes = 0, hasOutput = false;

  function utf8(value, limit, kind) {
    if (limit < 0) throw new SafeError(kind + " exceeds its UTF-8 byte limit");
    let size = 0;
    for (let i = 0; i < value.length; i++) {
      const unit = charAt(value, i);
      if (unit === 0) throw new SafeError(kind + " contains NUL");
      if (unit >= 0xd800 && unit <= 0xdbff) {
        const low = charAt(value, ++i);
        if (!(low >= 0xdc00 && low <= 0xdfff))
          throw new SafeError(kind + " contains an unpaired surrogate");
        size += 4;
      } else if (unit >= 0xdc00 && unit <= 0xdfff) {
        throw new SafeError(kind + " contains an unpaired surrogate");
      } else {
        size += unit < 0x80 ? 1 : unit < 0x800 ? 2 : 3;
      }
      if (size > limit) throw new SafeError(kind + " exceeds its UTF-8 byte limit");
    }
    return size;
  }

  function dataProperty(object, key, kind) {
    const desc = getOwnPropertyDescriptor(object, key);
    if (!desc || !own(desc, "value"))
      throw new SafeError(kind + " must contain only own data properties");
    return desc.value;
  }

  // Detach JSON data from the guest, without calling toJSON or inheriting it
  // from a guest-modified prototype. Account for JSON escapes while copying.
  // RPC data also disallows accessors and reserves a level for the envelope.
  function copyJSON(value, limit, kind, maxDepth) {
    const seen = new SafeSet();
    const strict = maxDepth !== undefined;
    function spend(bytes) {
      limit -= bytes;
      if (limit < 0) throw new SafeError(kind + " exceeds its JSON byte limit");
    }
    function visit(item, depth) {
      if (item === null || typeof item === "boolean" ||
          (typeof item === "number" && isFinite(item))) {
        spend(stringify(item).length);
        return item;
      }
      if (typeof item === "string") {
        utf8(item, limit, kind);
        spend(utf8(stringify(item), limit, kind));
        return item;
      }
      if (typeof item !== "object" || setHas(seen, item))
        throw new SafeError(kind + " must be JSON data (no cycles or unsupported values)");
      if (strict && depth >= maxDepth) throw new SafeError(kind + " is too deeply nested");
      setAdd(seen, item);
      spend(2);
      let result;
      if (isArray(item)) {
        result = setPrototypeOf([], null);
        const size = strict ? dataProperty(item, "length", kind) : item.length;
        if (strict && (!isInteger(size) || size < 0 || size > limit))
          throw new SafeError(kind + " has an invalid array length");
        if (strict && bridged && ownKeys(item).length !== size + 1)
          throw new SafeError(kind + " contains array properties not representable in JSON");
        for (let i = 0; i < size; i++) {
          if (i) spend(1);
          if (strict) {
            result[i] = visit(dataProperty(item, i, kind), depth + 1);
          } else {
            if (!own(item, i)) throw new SafeError(kind + " contains a sparse array");
            result[i] = visit(item[i], depth + 1);
          }
        }
      } else {
        const proto = getPrototypeOf(item);
        if (proto !== plainPrototype && proto !== null)
          throw new SafeError(kind + " must be a plain JSON object");
        result = create(null);
        const keys = ownKeys(item);
        for (let i = 0; i < keys.length; i++) {
          const key = keys[i];
          if (typeof key !== "string") throw new SafeError(kind + " contains a symbol key");
          visit(key, depth + 1);
          spend(i ? 2 : 1);
          result[key] = visit(strict ? dataProperty(item, key, kind) : item[key], depth + 1);
        }
      }
      setDelete(seen, item);
      return result;
    }
    return visit(value, 0);
  }

  function display(value) {
    return typeof value === "string" ? value : stringify(copyJSON(value, MAX_OUT, "output"));
  }

  function append(line) {
    const sep = hasOutput ? "\n" : "";
    outputBytes += sep.length + utf8(line, MAX_OUT - outputBytes - sep.length, "output");
    output += sep + line;
    hasOutput = true;
  }

  function text(value) {
    append(display(value));
  }

  function load(key) {
    key = toString(key);
    utf8(key, MAX_STATE, "state key");
    if (own(writes, key) && writes[key] === null) return undefined;
    const state = own(writes, key) ? writes : snapshot;
    if (own(state, key)) return parse(stringify(copyJSON(state[key], MAX_STATE, "state value")));
  }

  function store(key, value) {
    key = toString(key);
    utf8(key, MAX_STATE, "state key");
    writes[key] = value === undefined ? null : copyJSON(value, MAX_STATE, "state value");
  }

  function toolError(code) {
    const error = new SafeError(code);
    const desc = create(null);
    desc.value = code;
    defineProperty(error, "code", desc);
    return error;
  }

  let toolBusy = false;
  function toolArguments(args, limit) {
    if (args === undefined) args = create(null);
    try {
      if (!args || typeof args !== "object" || isArray(args))
        throw new SafeError("tool arguments must be an object");
      return stringify(copyJSON(args, limit, "tool arguments", MAX_REQUEST_DEPTH - 1));
    } catch (_) {
      throw toolError("invalid_arguments");
    }
  }

  function hostCall(name, args, overhead) {
    if (toolBusy) throw toolError("invalid_arguments");
    toolBusy = true;
    try {
      // The private callable blocks until it has copied a reply. Holding
      // the guard through validation also blocks reentry from proxy traps.
      return nativeCall(name, toolArguments(args, MAX_REQUEST - overhead));
    } finally {
      toolBusy = false;
    }
  }

  function installTools() {
    if (roster === undefined || (isArray(roster) && roster.length === 0)) {
      freeze(tools);
      return;
    }
    if (!isArray(roster) || roster.length > (bridged ? MAX_ROSTER : 3) || typeof nativeCall !== "function")
      throw new SafeError("invalid tool roster");
    let hasSwarm = false;
    for (let i = 0; i < roster.length; i++) {
      const entry = roster[i];
      if (!entry || typeof entry !== "object") throw new SafeError("invalid tool roster");
      const { name, description, inputSchema } = entry;
      // Names in bridged rosters are checked by cm_rpc_request_name in C.
      if (typeof name !== "string" || (!bridged &&
          name !== "read_file" && name !== "grep" && name !== "glob") ||
          own(descriptions, name) || typeof description !== "string" ||
          !inputSchema || typeof inputSchema !== "object" || isArray(inputSchema))
        throw new SafeError("invalid tool roster");
      // Account for the complete frame (including the tag and a full uint32 id).
      const overhead = ('Q{"id":4294967295,"name":"' + name + '","arguments":}').length;
      if (name === SWARM_CALL) {
        if (hasSwarm) throw new SafeError("invalid tool roster");
        hasSwarm = true;
        const swarm = create(null);
        swarm.run = async (args) => hostCall(name, args, overhead).value;
        const descriptor = create(null);
        descriptor.value = freeze(swarm);
        defineProperty(globalThis, "swarm", descriptor);
      } else {
        descriptions[name] = stringify({ name, description, inputSchema });
        tools[name] = async (args) => hostCall(name, args, overhead);
      }
    }
    freeze(tools);
  }

  function exposedTools() {
    if (!bridged && ownKeys(tools).length === 0) return tools;
    // Match Go's denial on invocation without adding denied registry entries.
    const prototypeNames = new SafeSet(ownKeys(plainPrototype));
    const deny = () => { throw toolError("unknown_tool"); };
    return new Proxy(tools, {
      get(target, name) {
        if (own(target, name)) return target[name];
        if (typeof name === "string" && name !== "then" && !setHas(prototypeNames, name))
          return deny;
      },
    });
  }

  async function describeTools(names) {
    if (names === undefined) names = ownKeys(descriptions);
    if (!isArray(names)) throw toolError("invalid_arguments");
    const length = dataProperty(names, "length", "tool names");
    if (!isInteger(length) || length < 0 || length > MAX_STATE)
      throw toolError("invalid_arguments");
    const result = setPrototypeOf([], null);
    let remaining = MAX_STATE - 2;
    for (let i = 0; i < length; i++) {
      const name = dataProperty(names, i, "tool names");
      if (typeof name !== "string" || !own(descriptions, name)) throw toolError("unknown_tool");
      const encoded = descriptions[name];
      if (i) remaining--;
      remaining -= utf8(encoded, remaining, "tool descriptions");
      result[i] = parse(encoded);
    }
    return setPrototypeOf(result, arrayPrototype);
  }

  async function sleep(ms) {
    if (!isInteger(ms) || ms < 0 || ms > 1000)
      throw new SafeError("sleep milliseconds must be an integer between 0 and 1000");
    if (typeof nativeSleep !== "function") throw new SafeError("sleep is unavailable");
    nativeSleep(ms);
  }

  function settleInOrder(promises) {
    if (!isArray(promises)) throw new SafeError("settleInOrder expects an array");
    const ready = create(null);
    let wake, head = 0, tail = 0;
    const count = promises.length;
    function push(result) {
      ready[tail++] = result;
      if (wake) {
        const resolve = wake;
        wake = undefined;
        resolve();
      }
    }
    for (let index = 0; index < count; index++) {
      then(promiseResolve(promises[index]),
        (value) => push({ index, status: "fulfilled", value }),
        (reason) => push({ index, status: "rejected", reason }));
    }
    return (async function* () {
      while (head < count) {
        if (head === tail) await new SafePromise((resolve) => { wake = resolve; });
        const result = ready[head];
        delete ready[head++];
        yield result;
      }
    })();
  }

  const console = create(null);
  console.log = (...values) => {
    let line = "", bytes = 0;
    for (let i = 0; i < values.length; i++) {
      const part = values[i] === undefined ? "undefined" : display(values[i]);
      bytes += (i ? 1 : 0) + utf8(part, MAX_OUT - bytes - (i ? 1 : 0), "output");
      line += (i ? " " : "") + part;
    }
    append(line);
  };
  freeze(console);

  function packet(ok, out, delta, error) {
    const result = create(null);
    result.ok = ok;
    result.output = out;
    result.writes = delta;
    result.error = error;
    const encoded = stringify(result);
    utf8(encoded, MAX_PACKET, "result packet");
    return encoded;
  }

  try {
    utf8(code, MAX_CODE, "code");
    installTools();
    const body = AsyncFunction("text", "load", "store", "tools", "describeTools", "sleep",
      "settleInOrder", "console", '"use strict";\n' + code);
    const value = await apply(body, undefined,
      [text, load, store, exposedTools(), describeTools, sleep, settleInOrder, console]);
    if (value !== undefined) text(value);
    copyJSON(writes, MAX_STATE, "state writes");
    return packet(true, output, writes, "");
  } catch (error) {
    let message = "Error: exception could not be displayed";
    try {
      const reason = toString(error);
      const diagnostic = includes(reason, "Error:") ? reason : "Error: " + reason;
      utf8(diagnostic, 4096, "error message");
      message = diagnostic;
    } catch (_) {}
    try {
      return packet(false, output, create(null), message);
    } catch (_) {
      return packet(false, "", create(null), message);
    }
  }
})
