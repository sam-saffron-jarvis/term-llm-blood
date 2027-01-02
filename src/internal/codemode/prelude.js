(async function (code, snapshot, roster, nativeCall, bridged, compileBody, nativeEmit, nativeImage) {
  "use strict";

  // Keep these in sync with code.h. QuickJS has no TextEncoder or OS modules.
  const MAX_CODE = 65536, MAX_STATE = 65536, MAX_OUT = 32768, MAX_PACKET = 131072;
  const MAX_REQUEST = 8192, MAX_REQUEST_DEPTH = 32;
  // Keep this internal name and roster limit in sync with code_bridge_rpc.h.
  const SWARM_CALL = "swarm.run", MAX_ROSTER = 64;
  const { create, freeze, getPrototypeOf, setPrototypeOf, getOwnPropertyDescriptor, defineProperty } = Object;
  const arrayPrototype = Array.prototype;
  const plainPrototype = Object.prototype;
  const own = Function.prototype.call.bind(plainPrototype.hasOwnProperty);
  const charAt = Function.prototype.call.bind(String.prototype.charCodeAt);
  const includes = Function.prototype.call.bind(String.prototype.includes);
  const startsWith = Function.prototype.call.bind(String.prototype.startsWith);
  const slice = Function.prototype.call.bind(String.prototype.slice);
  const { ownKeys } = Reflect;
  const { stringify, parse } = JSON;
  const isArray = Array.isArray;
  const { isFinite, isInteger } = Number;
  const toString = String, SafeError = Error, SafePromise = Promise, SafeSet = Set;
  const setHas = Function.prototype.call.bind(Set.prototype.has);
  const setAdd = Function.prototype.call.bind(Set.prototype.add);
  const setDelete = Function.prototype.call.bind(Set.prototype.delete);
  const promiseResolve = Promise.resolve.bind(Promise);
  const promiseReject = Promise.reject.bind(Promise);
  const then = Function.prototype.call.bind(Promise.prototype.then);
  /* generated swarm help */
  const nativeSleep = globalThis.__cm_sleep;
  // Only the bounded, injected wrapper should be callable by the guest.
  Reflect.deleteProperty(globalThis, "__cm_sleep");

  const tools = create(null);
  const descriptions = create(null);
  const written = create(null);
  setPrototypeOf(snapshot, null);
  let output = "", outputBytes = 0, emitted = 0, requests = 0, fatal = "";

  function request() {
    if (!fatal && ++requests > 64) fatal = "call_limit";
    if (fatal) throw new SafeError(fatal);
  }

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
  function copyJSON(value, limit, kind, maxDepth, forGuest = false) {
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
        throw new SafeError("invalid_json: unsupported or cyclic value");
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
            if (!own(item, i)) throw new SafeError("invalid_json: unsupported or cyclic value");
            result[i] = visit(item[i], depth + 1);
          }
        }
        // Restore ordinary array methods only for the in-cell working value.
        // Copies used for serialization stay detached from guest prototypes.
        if (forGuest) setPrototypeOf(result, arrayPrototype);
      } else {
        const proto = getPrototypeOf(item);
        if (proto !== plainPrototype && proto !== null)
          throw new SafeError("invalid_json: not a JSON object");
        result = create(null);
        const keys = ownKeys(item);
        for (let i = 0; i < keys.length; i++) {
          const key = keys[i];
          if (typeof key !== "string") throw new SafeError("invalid_json: symbol key");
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
    if (!fatal && ++emitted > (bridged ? 1024 : 128)) fatal = "output_limit";
    if (fatal) throw new SafeError(fatal);
    if (!line) return;
    const sep = outputBytes && charAt(output, output.length - 1) !== 10 && charAt(line, 0) !== 10 ? "\n" : "";
    outputBytes += sep.length + utf8(line, MAX_OUT - outputBytes - sep.length, "output");
    const part = sep + line;
    if (bridged) nativeEmit(part);
    output += part;
  }

  function text(value) {
    append(display(value));
  }

  function image(value) {
    if (!fatal && ++emitted > 1024) fatal = "output_limit";
    if (fatal) throw new SafeError(fatal);
    // Send JSON data only. The host, not the guest, validates the block and
    // resolves its handle; its failure is outside guest try/catch.
    let wire = "0";
    try { wire = stringify(copyJSON(value, 22370648, "image", 32)); } catch (_) {}
    nativeImage(wire);
  }

  function load(key) {
    key = toString(key);
    utf8(key, MAX_STATE, "state key");
    return snapshot[key];
  }

  function store(key, value) {
    key = toString(key);
    utf8(key, MAX_STATE, "state key");
    if (value === undefined) delete snapshot[key];
    else snapshot[key] = copyJSON(value, MAX_STATE, "state value", undefined, true);
    written[key] = true;
  }

  function stateWrites() {
    const writes = create(null);
    const keys = ownKeys(written);
    for (let i = 0; i < keys.length; i++) {
      const key = keys[i];
      // A singleton array carries a JSON value (including null); bare null deletes.
      if (!own(snapshot, key)) {
        writes[key] = null;
        continue;
      }
      const value = copyJSON(snapshot[key], MAX_STATE, "state value", 62);
      if (bridged && (includes(key, "cell-image:") || includes(stringify(value), "cell-image:"))) {
        fatal = "state_image_handle";
        throw new SafeError(fatal);
      }
      writes[key] = [value];
    }
    return copyJSON(writes, MAX_STATE, "state writes");
  }

  function toolError(code, message = code) {
    const error = new SafeError(message);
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
      // Block reentry from argument proxy traps, not independent requests.
      const encoded = toolArguments(args, MAX_REQUEST - overhead);
      request();
      return nativeCall(name, encoded);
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
      const { name, description, inputSchema, outputSchema, returns, schema_hash } = entry;
      // Names in bridged rosters are checked by cm_rpc_request_name in C.
      if (typeof name !== "string" || (!bridged &&
          name !== "read_file" && name !== "grep" && name !== "glob") ||
          own(descriptions, name) || typeof description !== "string" ||
          !inputSchema || typeof inputSchema !== "object" || isArray(inputSchema))
        throw new SafeError("invalid tool roster");
      // Account for the complete frame (including the tag and a full uint32 id).
      const overhead = ('Q{"id":4294967295,"name":"' + name + '","arguments":}').length;
      if (name === SWARM_CALL) {
        const limit = entry.swarmLimit;
        if (hasSwarm || (limit !== undefined && (!isInteger(limit) || limit <= 0)))
          throw new SafeError("invalid tool roster");
        hasSwarm = true;
        const swarm = create(null);
        if (limit !== undefined)
          swarm.help = swarmHelpFactory(swarmHelpOverview.replace("{{host_limit}}", toString(limit)));
        const callSwarm = async (operation, args, requestOverhead) => {
          try {
            return (await hostCall(operation, args, requestOverhead)).value;
          } catch (error) {
            // The broker audits the stable prefix as not_dispatched. Expose the
            // reason separately from the machine-readable code in the guest.
            const message = getOwnPropertyDescriptor(error, "message");
            if (message && typeof message.value === "string") {
              for (const code of ["invalid_swarm", "permission_denied"]) {
                const prefix = code + ": ";
                if (startsWith(message.value, prefix))
                  throw toolError(code, slice(message.value, prefix.length));
              }
            }
            throw error;
          }
        };
        swarm.run = (args) => callSwarm(name, args, overhead);
        if (limit !== undefined) {
          swarm.list = () => callSwarm("swarm.list", {}, overhead + 1);
          swarm.read = (id, options) => callSwarm("swarm.read", { ...options, id }, overhead + 1);
          swarm.post = (id, options) => callSwarm("swarm.post", { ...options, id }, overhead + 1);
        }
        const descriptor = create(null);
        descriptor.value = freeze(swarm);
        defineProperty(globalThis, "swarm", descriptor);
      } else if (name !== "swarm.list" && name !== "swarm.read" && name !== "swarm.post") {
        descriptions[name] = typeof schema_hash === "string"
          ? stringify({ description, inputSchema, name, outputSchema, returns, schema_hash })
          : stringify({ name, description, inputSchema });
        tools[name] = async (args) => hostCall(name, args, overhead);
      }
    }
    freeze(tools);
  }

  function exposedTools() {
    if (!bridged && ownKeys(tools).length === 0) return tools;
    // Match Go's denial on invocation without adding denied registry entries.
    const prototypeNames = new SafeSet(ownKeys(plainPrototype));
    return new Proxy(tools, {
      get(target, name) {
        if (own(target, name)) return target[name];
        if (typeof name === "string" && name !== "then" && !setHas(prototypeNames, name)) {
          return () => {
            throw toolError("unknown_tool", "unknown_tool: " + name +
              "; use Object.keys(tools) to list available tools and describeTools to inspect their arguments");
          };
        }
      },
    });
  }

  async function describeTools(names) {
    request();
    if (names === undefined) {
      if (bridged) throw new SafeError("invalid_json: unsupported or cyclic value");
      names = ownKeys(descriptions);
    } else if (names === null) return [];
    if (!isArray(names)) throw toolError("host_error", "invalid_arguments");
    const length = dataProperty(names, "length", "tool names");
    if (!isInteger(length) || length < 0) throw toolError("host_error", "invalid_arguments");
    if (length > 64) throw toolError("description_limit", "too many names");
    const result = setPrototypeOf([], null);
    let remaining = (bridged ? 256 * 1024 : MAX_STATE) - 2;
    for (let i = 0; i < length; i++) {
      const item = dataProperty(names, i, "tool names");
      const name = item === null && bridged ? "" : item;
      if (typeof name !== "string") throw toolError("host_error", "invalid_arguments");
      if (!own(descriptions, name)) {
        if (!bridged) throw toolError("unknown_tool");
        throw toolError("permission_denied", "tool outside admitted capability ceiling: " + name);
      }
      const encoded = descriptions[name];
      if (i) remaining--;
      try {
        remaining -= utf8(encoded, remaining, "tool descriptions");
      } catch (error) {
        if (!bridged) throw error;
        throw toolError("description_limit", "schemas too large; request fewer");
      }
      result[i] = parse(encoded);
    }
    return setPrototypeOf(result, arrayPrototype);
  }

  function sleep(ms) {
    try {
      if (toolBusy) throw toolError("invalid_arguments");
      request();
      if (ms === null) ms = 0;
      if (!isFinite(ms) || ms < 0 || ms > 1000)
        throw toolError("host_error", "invalid_sleep: max 1000ms");
      return nativeSleep(ms);
    } catch (error) {
      return promiseReject(error);
    }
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
    Object.assign(globalThis, { text, load, store, tools: exposedTools(), describeTools, sleep,
                                settleInOrder, console });
    if (bridged) defineProperty(globalThis, "image", {value: image, configurable: true, writable: true});
    const body = compileBody(code);
    const run = function (body) { return body(); };
    const value = await (bridged ? run(body) : body());
    if (fatal) return packet(false, output, create(null), fatal);
    if (value !== undefined) text(value);
    if (nativeSleep() > 0 || (typeof nativeCall === "function" && nativeCall() > 0))
      return packet(false, output, create(null), "unawaited_calls: external effects may still be running");
    toolBusy = true;
    return packet(true, output, stateWrites(), "");
  } catch (error) {
    // Converting a user-thrown value can invoke guest code. Never allow that
    // code to dispatch another external effect while recording the failure.
    toolBusy = true;
    let reason = "<unprintable exception>";
    try {
      const rendered = toString(error);
      utf8(rendered, 4096, "error message");
      reason = rendered;
    } catch (_) {}
    if (!fatal && error !== null && (typeof error === "object" || typeof error === "function")) {
      try {
        const stack = error.stack;
        if (typeof stack === "string" && stack !== "") {
          utf8(stack, 4096 - utf8(reason, 4096, "error message") - 1, "error stack");
          reason += "\n" + stack;
        }
      } catch (_) {}
    }
    const message = fatal || "script_error: " + reason;
    try {
      return packet(false, output, create(null), message);
    } catch (_) {
      return packet(false, "", create(null), message);
    }
  }
})
