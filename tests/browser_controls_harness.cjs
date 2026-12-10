// Runs the actual page script in a small DOM/event harness over real room HTTP.
// It does not emulate browser defaults, pointer capture, or timer scheduling.
// For paired-strict, pass the strict room's --termination path as the fourth argument.
const assert = require('node:assert/strict');
const {execFileSync} = require('node:child_process');
const {mkdtemp, readFile, rm, writeFile} = require('node:fs/promises');
const {tmpdir} = require('node:os');
const {join} = require('node:path');
const vm = require('node:vm');
const {setTimeout: sleep} = require('node:timers/promises');
const base = process.argv[2];
const mode = process.argv[3];
const terminationPath = process.argv[4];

const events = new Map(), documentEvents = new Map(), calls = [];
const makeButton = (key) => ({
  disabled: false, dataset: {key}, attributes: {},
  setAttribute(name, value) { this.attributes[name] = value; },
  setPointerCapture() {},
});
const elements = {
  'seat-invite': {value:''},
  car: makeButton(), walker: makeButton(), leave: makeButton(),
  ready: makeButton(), 'trial-feedback': {textContent: ''},
  role: {textContent: ''}, tick: {textContent: ''}, 'current-input': {textContent: ''},
  'submitted-target': {textContent: ''}, 'acknowledged-target': {textContent: ''},
  status: {textContent: ''}, slots: {textContent: ''},
  mark: makeButton(), 'mark-confirmed': {...makeButton(), disabled:true},
  'capture-status': {textContent: ''}, 'copy-marks': {...makeButton(), disabled:true},
  'mark-feedback': {textContent: ''}, 'save-ticket': makeButton(),
  'ticket-feedback': {textContent: ''},
  marks: {value:'', focus(){this.onfocus();}, select(){this.selected=true;}},
};
const touch = Object.fromEntries(['Up', 'Left', 'Right', 'Down'].map(
  key => [key, makeButton('Arrow'+key)]
));
const noop = () => {};
elements.map = {getContext: () => new Proxy({}, {
  get(target, key) {return target[key] ?? noop;},
})};

const downloads=[], blobs=new Map();
const document = {
  createElement(tag) {
    assert.equal(tag,'a');
    return {click(){downloads.push({name:this.download,blob:blobs.get(this.href)});},remove(){}};
  },
  body:{appendChild(){}},

  hidden: false, focused: true,
  hasFocus() { return this.focused; },
  addEventListener(name, fn) {documentEvents.set(name, fn);},
  getElementById(id) {return elements[id];},
  querySelector(selector) {return elements[selector.slice(1)];},
  querySelectorAll(selector) {
    assert.equal(selector, '[data-key]');
    return Object.values(touch);
  },
};
let polling, slotPolling, capturePolling, lastObservation, frozenObservation, suspendedObservation;
let rejectAction=false, loseObservation=false;
let captureResponse, ticketResponse, suspendedTicket, clockOffset=0;
let clipboardText, failClipboard=false;
const context = vm.createContext({
  document, AbortController, Blob, TypeError, location: new globalThis.URL(base),
  URL:{
    createObjectURL(blob){const key='blob:'+blobs.size;blobs.set(key,blob);return key;},
    revokeObjectURL(key){blobs.delete(key);},
  },
  performance: {now:()=>performance.now()+clockOffset}, clearTimeout, setTimeout,
  addEventListener(name, fn) {events.set(name, fn);},
  setInterval(fn, ms) {
    if (ms===50) polling={fn,ms}; else if(ms===1000) slotPolling={fn,ms}; else capturePolling={fn,ms};
  },
  navigator: {clipboard: {async writeText(value) {
    if(failClipboard) throw new Error('No clipboard');
    clipboardText=value;
  }}},
  async fetch(path, options) {
    calls.push({path, method: options.method, auth: options.headers.Authorization, invite: options.headers["X-OPG-Seat-Invite"], redirect: options.redirect, cache: options.cache, body: options.body && JSON.parse(options.body)});
    if (path === '/capture-status' && captureResponse) {
      const {status=200, body}=captureResponse;
      return {ok: status===200, status, json: async () => body};
    }
    if (path === '/capture-ticket') {
      if(suspendedTicket)await suspendedTicket;
      const {status=200,body}=ticketResponse;
      return {ok:status===200,status,json:async()=>body};
    }
    if (path === '/observation') {
      if (loseObservation) throw new TypeError('fetch failed');
      if (frozenObservation) return {ok: true, json: async () => frozenObservation};
    }
    if (path === '/action' && rejectAction) {
      return {ok: false, status: 400, json: async () => ({error:'Action tick must be within the next six ticks'})};
    }
    const response = await fetch(base+path, options);
    if (path === '/observation' && response.ok) {
      const data = await response.json();
      lastObservation = data;
      if (suspendedObservation) {
        const pause = suspendedObservation;
        suspendedObservation = null;
        pause.started();
        await pause.release;
      }
      return {ok: true, json: async () => data};
    }
    return response;
  }
});

const event = props => ({preventDefault() {this.prevented = true;}, ...props});
function key(name, direction, props) {
  const e = event({key: 'Arrow'+direction, ...props});
  events.get(name)(e);
  return e;
}
function pointer(target, name, id, props) {
  const e = event({pointerId: id, pointerType: 'touch', ...props});
  touch[target][name==='lostpointercapture'?'onlostpointercapture':'onpointer'+name](e);
  return e;
}
const actions = () => calls.filter(call => call.path === '/action');
async function nextCommand() {
  const count = actions().length;
  for (let tries = 0; tries < 40; ++tries) {
    await polling.fn();
    if (actions().length > count) {
      const body = actions().at(-1).body;
      assert.equal(body.source_observation_tick, lastObservation.tick);
      assert.equal(body.observation_receipt, lastObservation.observation_receipt);
      return body.action;
    }
    await sleep(15);
  }
  throw new Error('No command observed from page');
}
const carStop = {steer: 0, throttle: 0, brake: 1};
const walkerStop = {dx: 0, dy: 0, speed: 0};

async function pollUntil(predicate) {
  for (let tries = 0; tries < 40; ++tries) {
    await polling.fn();
    if (predicate()) return;
    await sleep(15);
  }
  assert.fail('Expected browser state did not arrive');
}

async function assertStagingHolds(pose) {
  for(let i=0;i<4;++i){
    await sleep(55);
    await polling.fn();
    assert.equal(elements.tick.textContent,'Map tick: 0');
    assert.equal(lastObservation.tick,0);
    assert.deepEqual(lastObservation.ego,pose);
  }
  assert.equal(actions().length,0);
}

async function joinPeer(role) {
  const response=await fetch(base+'/join',{method:'POST',body:JSON.stringify({role,mode:'policy'})});
  assert.equal(response.status,201);
  return response.json();
}

async function readTermination() {
  for(let tries=0;tries<40;++tries){
    try{return JSON.parse(await readFile(terminationPath,'utf8'));}
    catch(error){if(error.code!=='ENOENT')throw error;}
    await sleep(25);
  }
  assert.fail('Strict room did not publish termination evidence');
}

async function assertGeneratedPlayback() {
  const directory = await mkdtemp(join(tmpdir(), 'opg-playback-'));
  try {
    const trace = join(directory, 'trace.jsonl');
    const playback = join(directory, 'playback.html');
    const frames = [1, 2, 3].map(tick => ({
      backend: 'kinematic-dev', tick, actors: [], events: [{type: 'event-'+tick}],
      road: {crossing_x: 0, half_width: 4, crossing_half_width: 1.6},
    }));
    await writeFile(trace, [{schema: 1, type: 'manifest'}, ...frames].map(row => JSON.stringify(row)).join('\n')+'\n');
    const python = process.env.PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
    execFileSync(python, [join(__dirname, '..', 'opg', 'replay.py'), trace, playback],
      {stdio: 'inherit', timeout: 5000});
    const [markup, script] = (await readFile(playback, 'utf8')).split('<script>');
    assert.doesNotMatch(markup, /Leave seat|Map tick: unavailable|Ready with current controls|Staging acknowledgment|Last live queue acknowledgment|Seat invite/);
    const ids = new Set([...markup.matchAll(/\sid=(["'])(.*?)\1/g)].map(match => match[2]));
    for (const id of ['map', 'status', 'goals', 'map-legend', 'play', 'scrub']) assert.ok(ids.has(id), id);
    for (const [, , description] of markup.matchAll(/\saria-describedby\s*=\s*(["'])(.*?)\1/gi)) {
      for (const id of description.trim().split(/\s+/)) assert.ok(ids.has(id), 'Missing replay description: '+id);
    }
    assert.match(markup, /<button id="play">/);
    assert.match(markup, /<input id="scrub" type="range"/);
    const replay = {map: elements.map, status: {}, scrub: {}, play: {}};
    let advance;
    vm.runInNewContext(script.split('</script>')[0], {
      document: {querySelector: selector => replay[selector.slice(1)]},
      setInterval(fn) {advance = fn;},
    });
    assert.equal(replay.scrub.max, 2);
    const checkFrame = index => {
      const frame = frames[index];
      assert.equal(Number(replay.scrub.value), index);
      assert.equal(replay.status.textContent, 'kinematic-dev · tick '+frame.tick+' · '+frame.events[0].type);
    };
    checkFrame(0);
    replay.play.onclick();
    advance();
    checkFrame(1);
    advance();
    checkFrame(2);
    replay.scrub.value = '0';
    replay.scrub.oninput();
    checkFrame(0);
  } finally {
    await rm(directory, {recursive: true, force: true});
  }
}

async function assertEndedStates(script) {
  const closed = 'Connection lost — outcome unconfirmed';
  const stopped = 'Ended · Room stopped. Trial outcome unconfirmed.';
  const clean = 'Ended · Room stopped cleanly.';
  for (const [firstStatus, reason, firstMessage, closedMessage] of [
    [503, null, stopped, stopped],
    [200, 'graceful_stop', clean, clean],
    [503, 'actor_left', 'Ended · Trial interrupted because a participant left.',
      'Ended · Trial interrupted because a participant left.'],
    [503, 'lease_expired', 'Ended · Trial interrupted because a seat timed out.',
      'Ended · Trial interrupted because a seat timed out.'],
    [null, null, closed, closed],
  ]) {
    const roomElements = Object.fromEntries(Object.entries(elements).map(([id, element]) => [id, {...element}]));
    const roomDocument = {...document, getElementById: id => roomElements[id],
      querySelector: selector => roomElements[selector.slice(1)],
      querySelectorAll: () => Object.values(touch).map(button => makeButton(button.dataset.key)),
    };
    const world = {
      tick: 5, actors: [], road: {crossing_x: 0, half_width: 4, crossing_half_width: 1.6},
    };
    const termination = reason && {termination_schema: 1, kind: 'opg_paired_trial_termination',
      stage: 'started', last_tick: 5, trace_sha256: 'a'.repeat(64), reason};
    let worldCalls = 0, tickRoom, closeListener = false, clock = 0;
    vm.runInNewContext(script, {
      ...context, document: roomDocument, performance: {now: () => clock}, TypeError,
      addEventListener() {},
      setInterval(fn, ms) {if (ms === 50) tickRoom = fn;},
      async fetch(path) {
        if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
        worldCalls++;
        if (closeListener || (worldCalls === 2 && firstStatus === null)) throw new TypeError('fetch failed');
        if (worldCalls === 1) return {ok: true, status: 200, json: async () => world};
        return {ok: firstStatus === 200, status: firstStatus,
          json: async () => termination ? {termination} : {error: 'Simulation stopped'}};
      },
    });
    await sleep(0); // let the initial world snapshot settle
    assert.match(roomElements.status.textContent, /^Live/);
    clock += 100;
    await tickRoom();
    assert.equal(roomElements.status.textContent, firstMessage);
    assert.equal(roomElements.car.disabled, firstStatus !== null);
    closeListener = true;
    clock += 100;
    await tickRoom();
    assert.equal(worldCalls, 3);
    assert.equal(roomElements.status.textContent, closedMessage);
  }
}

async function runRoomScenario(script, steps) {
  const roomElements = Object.fromEntries(Object.entries(elements).map(([id, element]) => [id, {...element}]));
  const roomDocument = {...document, getElementById: id => roomElements[id],
    querySelector: selector => roomElements[selector.slice(1)],
    querySelectorAll: () => Object.values(touch).map(button => makeButton(button.dataset.key)),
  };
  let tickRoom, clock = 0, call = 0;
  vm.runInNewContext(script, {
    ...context, document: roomDocument, performance: {now: () => clock}, TypeError,
    addEventListener() {},
    setInterval(fn, ms) {if (ms === 50) tickRoom = fn;},
    async fetch(path) {
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      const step = steps[Math.min(call++, steps.length - 1)];
      if (step.throw) throw new TypeError('fetch failed');
      return {ok: step.status === 200, status: step.status, json: async () => step.body};
    },
  });
  await sleep(0); // let the initial world snapshot settle
  return {roomElements, advance: async () => {clock += 100; await tickRoom();}};
}

async function assertFreshRoomRecovery(script) {
  const worldAt = tick => ({tick, actors: [], road: {crossing_x: 0, half_width: 4, crossing_half_width: 1.6}});
  const live = tick => ({status: 200, body: worldAt(tick)});
  const stopped = {status: 503, body: {error: 'Simulation stopped'}};
  const ended = reason => ({status: 503, body: {termination: {termination_schema: 1,
    kind: 'opg_paired_trial_termination', stage: 'started', last_tick: 5,
    trace_sha256: 'a'.repeat(64), reason}}});
  const clean = 'Ended · Room stopped cleanly.';
  const waiting0 = 'Waiting · Watching the room at tick 0.';
  const rolesEnabled = room => room.car.disabled === false && room.walker.disabled === false;
  const rolesDisabled = room => room.car.disabled === true && room.walker.disabled === true;

  // Clean end, bare 503 preserves it, then a fresh tick-0 room recovers live.
  {
    const {roomElements, advance} = await runRoomScenario(script,
      [live(5), {status: 200, body: ended('graceful_stop').body}, stopped, live(0), live(2)]);
    assert.match(roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(roomElements));
    await advance();
    assert.equal(roomElements.status.textContent, clean);
    assert.ok(rolesDisabled(roomElements));
    await advance(); // bare 503, no fresh snapshot: evidence survives
    assert.equal(roomElements.status.textContent, clean);
    assert.ok(rolesDisabled(roomElements));
    await advance(); // fresh room at tick 0: latch clears without reload
    assert.equal(roomElements.status.textContent, waiting0);
    assert.ok(rolesEnabled(roomElements));
    await advance();
    assert.match(roomElements.status.textContent, /^Live/);
    assert.equal(roomElements.tick.textContent, 'Map tick: 2');
  }

  // Interrupted end, then a fresh room already past tick 0 (tick regression).
  {
    const {roomElements, advance} = await runRoomScenario(script,
      [live(5), ended('actor_left'), live(2)]);
    await advance();
    assert.equal(roomElements.status.textContent,
      'Ended · Trial interrupted because a participant left.');
    assert.ok(rolesDisabled(roomElements));
    await advance();
    assert.match(roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(roomElements));
  }

  // Bare 503 end, then a fresh tick-0 room recovers.
  {
    const {roomElements, advance} = await runRoomScenario(script, [live(5), stopped, live(0)]);
    await advance();
    assert.equal(roomElements.status.textContent,
      'Ended · Room stopped. Trial outcome unconfirmed.');
    assert.ok(rolesDisabled(roomElements));
    await advance();
    assert.equal(roomElements.status.textContent, waiting0);
    assert.ok(rolesEnabled(roomElements));
  }

  // Termination evidence alone does not let a same-room continuation snapshot
  // resurrect the page. Even after a 503 confirms the stop, an equal or
  // continuing tick cannot distinguish a fresh room from the ended one, so
  // the latch holds; only a tick restart recovers without a reload.
  {
    const {roomElements, advance} = await runRoomScenario(script,
      [live(5), {status: 200, body: ended('graceful_stop').body}, live(6), stopped, live(7), live(2)]);
    await advance();
    assert.equal(roomElements.status.textContent, clean);
    await advance(); // tick 6 continuation claim: latch holds
    assert.equal(roomElements.status.textContent, clean);
    assert.ok(rolesDisabled(roomElements));
    await advance(); // 503 confirms the stop; evidence still shown
    assert.equal(roomElements.status.textContent, clean);
    await advance(); // tick 7 is beyond the ended room's last tick: ambiguous, latch holds
    assert.equal(roomElements.status.textContent, clean);
    assert.ok(rolesDisabled(roomElements));
    await advance(); // tick restart below the ended tick: fresh room
    assert.match(roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(roomElements));
  }

  // Evidence end without stop confirmation: a regressed tick alone does not
  // clear the latch (5 -> end(5) -> 4).
  {
    const {roomElements, advance} = await runRoomScenario(script,
      [live(5), {status: 200, body: ended('graceful_stop').body}, live(4), stopped, live(4)]);
    await advance();
    assert.equal(roomElements.status.textContent, clean);
    await advance(); // tick 4 before any 503 or loss: latch holds
    assert.equal(roomElements.status.textContent, clean);
    assert.ok(rolesDisabled(roomElements));
    await advance(); // 503 confirms the stop
    assert.equal(roomElements.status.textContent, clean);
    await advance(); // same tick 4 now proves a restart
    assert.match(roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(roomElements));
  }

  // Staging end at tick 0: a tick-0 snapshot does not revive the staging
  // room before stop confirmation (0 -> end(0) -> 0).
  {
    const stagingEnd = {status: 200, body: {termination: {termination_schema: 1,
      kind: 'opg_paired_trial_termination', stage: 'staging', last_tick: 0,
      trace_sha256: 'a'.repeat(64), reason: 'graceful_stop'}}};
    const {roomElements, advance} = await runRoomScenario(script,
      [live(0), stagingEnd, live(0), stopped, live(0)]);
    await advance();
    assert.equal(roomElements.status.textContent,
      'Ended · Room stopped cleanly before the trial started.');
    assert.ok(rolesDisabled(roomElements));
    await advance(); // tick 0 before confirmation: latch holds
    assert.equal(roomElements.status.textContent,
      'Ended · Room stopped cleanly before the trial started.');
    assert.ok(rolesDisabled(roomElements));
    await advance(); // 503 confirms the stop
    await advance(); // fresh staging room at tick 0 recovers
    assert.equal(roomElements.status.textContent, waiting0);
    assert.ok(rolesEnabled(roomElements));
  }

  // Listener loss after the latch permits recovery only on a tick restart;
  // a continuation snapshot after a transient failure holds the latch.
  {
    const {roomElements, advance} = await runRoomScenario(script,
      [live(5), {status: 200, body: ended('graceful_stop').body}, {throw: true}, live(6), live(2)]);
    await advance();
    assert.equal(roomElements.status.textContent, clean);
    await advance(); // listener loss: evidence survives
    assert.equal(roomElements.status.textContent, clean);
    assert.ok(rolesDisabled(roomElements));
    await advance(); // continuation tick after transient failure: latch holds
    assert.equal(roomElements.status.textContent, clean);
    assert.ok(rolesDisabled(roomElements));
    await advance(); // tick restart after loss: fresh room
    assert.match(roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(roomElements));
  }

  // Mid-trial tick regression without an ended latch stays sane.
  {
    const {roomElements, advance} = await runRoomScenario(script,
      [live(5), live(3), live(0), live(1)]);
    assert.equal(roomElements.tick.textContent, 'Map tick: 5');
    await advance();
    assert.match(roomElements.status.textContent, /^Live/);
    assert.equal(roomElements.tick.textContent, 'Map tick: 3');
    assert.ok(rolesEnabled(roomElements));
    await advance();
    assert.equal(roomElements.status.textContent, waiting0);
    await advance();
    assert.match(roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(roomElements));
  }
}

async function assertLatchRaces(script) {
  // Concurrent paths: a snapshot response selected before the room stopped
  // can be delivered after another poll reports 503. Pre-end responses must
  // never clear the latch or re-enable roles.
  const worldAt = tick => ({tick, actors: [], road: {crossing_x: 0, half_width: 4, crossing_half_width: 1.6}});
  // Compile the page script once: the order sweeps below create
  // hundreds of rooms, and recompiling per room pushed the
  // harness past its subprocess timeout.
  const compiledScript = new vm.Script(script);
  const stopped = 'Ended · Room stopped. Trial outcome unconfirmed.';
  const rolesEnabled = room => room.car.disabled === false && room.walker.disabled === false;
  const rolesDisabled = room => room.car.disabled === true && room.walker.disabled === true;
  const makeRoom = fetchImpl => {
    const roomElements = Object.fromEntries(Object.entries(elements).map(([id, element]) => [id, {...element}]));
    const roomDocument = {...document, getElementById: id => roomElements[id],
      querySelector: selector => roomElements[selector.slice(1)],
      querySelectorAll: () => Object.values(touch).map(button => makeButton(button.dataset.key)),
    };
    let tickRoom, slotRoom, captureRoom, clock = 0;
    const ctx = vm.createContext({
      ...context, document: roomDocument, performance: {now: () => clock}, TypeError,
      addEventListener() {},
      setInterval(fn, ms) {if (ms === 50) tickRoom = fn; else if (ms === 1000) slotRoom = fn; else if (ms === 1200) captureRoom = fn;},
      fetch: fetchImpl,
    });
    compiledScript.runInContext(ctx);
    return {ctx, roomElements,
      tick: () => {clock += 100; return tickRoom();},
      slots: () => slotRoom(),
      capture: () => captureRoom()};
  };

  // Delayed /world: the tick-5 snapshot resolves after /status reported 503.
  {
    let worldCalls = 0, resolveWorld, stopped503 = false;
    const {roomElements, tick, slots} = makeRoom(async path => {
      if (path === '/status') return stopped503
        ? {ok: false, status: 503, json: async () => ({state: 'stopped'})}
        : {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      if (worldCalls === 1) return {ok: true, status: 200, json: async () => worldAt(5)};
      if (worldCalls === 2) return new Promise(resolve => {
        resolveWorld = () => resolve({ok: true, status: 200, json: async () => worldAt(5)});
      });
      return {ok: true, status: 200, json: async () => worldAt(0)};
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/);
    const pending = tick(); // /world request in flight, response held
    stopped503 = true;
    await slots(); // /status 503 sets the latch first
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
    resolveWorld(); // pre-end snapshot arrives late
    await pending;
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
    await tick(); // post-latch snapshot at tick 0: fresh room recovers
    assert.equal(roomElements.status.textContent, 'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(roomElements));
  }

  // Delayed /observation with ego null: roles must stay disabled and the
  // banner consistent while the latch holds.
  {
    let worldTick = 5, resolveObservation, stopped503 = false;
    const {ctx, roomElements, tick, slots} = makeRoom(async path => {
      if (path === '/status') return stopped503
        ? {ok: false, status: 503, json: async () => ({state: 'stopped'})}
        : {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
      if (path === '/observation') return new Promise(resolve => {
        resolveObservation = () => resolve({ok: true, status: 200,
          json: async () => ({tick: 4, ego: null, nearby: []})});
      });
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      return {ok: true, status: 200, json: async () => worldAt(worldTick)};
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/);
    vm.runInContext("session={role:'car',token:'old',trialAt:0};syncButtons()", ctx);
    const pending = tick(); // /observation in flight
    stopped503 = true;
    await slots(); // 503 sets the latch; session is dropped
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
    resolveObservation(); // delayed ego-null observation arrives late
    await pending;
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
    await tick(); // spectator snapshot at the ended tick: ambiguous, holds
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
    worldTick = 1;
    await tick(); // tick restart after confirmed stop: fresh room
    assert.match(roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(roomElements));
  }

  // Status issued first: /status is in flight before the snapshot request
  // exists, the snapshot is held, then /status returns 503. The tick-0
  // snapshot was issued after the stopping request but before the latch was
  // set, so it is still a pre-end response and must not revive the room.
  {
    let statusCalls = 0, worldCalls = 0, resolveStatus, resolveWorld;
    const {roomElements, tick, slots} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        return new Promise(resolve => {
          resolveStatus = () => resolve({ok: false, status: 503, json: async () => ({state: 'stopped'})});
        });
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      if (worldCalls === 1) return {ok: true, status: 200, json: async () => worldAt(5)};
      if (worldCalls === 2) return new Promise(resolve => {
        resolveWorld = () => resolve({ok: true, status: 200, json: async () => worldAt(0)});
      });
      return {ok: true, status: 200, json: async () => worldAt(0)};
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/);
    const pendingSlots = slots(); // /status issued first, response held
    const pendingTick = tick(); // /world issued second, response held
    resolveStatus(); // 503 sets the latch while /world is in flight
    await pendingSlots;
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
    resolveWorld(); // pre-end tick-0 snapshot arrives late
    await pendingTick;
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
    await tick(); // snapshot requested after Ended: fresh staging room recovers
    assert.equal(roomElements.status.textContent, 'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(roomElements));
  }

  // Status issued first, delayed /observation with ego null: the held
  // observation must not enable roles while the banner says Ended.
  {
    let statusCalls = 0, worldTick = 5, resolveStatus, resolveObservation;
    const {ctx, roomElements, tick, slots} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        return new Promise(resolve => {
          resolveStatus = () => resolve({ok: false, status: 503, json: async () => ({state: 'stopped'})});
        });
      }
      if (path === '/observation') return new Promise(resolve => {
        resolveObservation = () => resolve({ok: true, status: 200,
          json: async () => ({tick: 0, ego: null, nearby: []})});
      });
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      return {ok: true, status: 200, json: async () => worldAt(worldTick)};
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/);
    vm.runInContext("session={role:'car',token:'old',trialAt:0};syncButtons()", ctx);
    const pendingSlots = slots(); // /status issued first, response held
    const pendingTick = tick(); // /observation issued second, response held
    resolveStatus(); // 503 sets the latch; session is dropped
    await pendingSlots;
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
    resolveObservation(); // pre-end ego-null observation arrives late
    await pendingTick;
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
    worldTick = 1;
    await tick(); // tick restart after confirmed stop: fresh room
    assert.match(roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(roomElements));
  }

  // Delayed 503 after recovery: an old /capture-status 503 held across the
  // latch and the fresh-room recovery must not end the replacement room.
  {
    let worldCalls = 0, captureCalls = 0, resolveCapture, stopped503 = false;
    const {roomElements, tick, slots, capture} = makeRoom(async path => {
      if (path === '/status') return stopped503
        ? {ok: false, status: 503, json: async () => ({state: 'stopped'})}
        : {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
      if (path === '/capture-status') {
        captureCalls++;
        if (captureCalls === 1) return {ok: true, status: 200,
          json: async () => ({schema: 1, snapshot_tick: 5, eligible_tick: null, reason: 'awaiting_pair'})};
        return new Promise(resolve => {
          resolveCapture = () => resolve({ok: false, status: 503, json: async () => ({state: 'stopped'})});
        });
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      return {ok: true, status: 200, json: async () => worldAt(worldCalls === 1 ? 5 : worldCalls === 2 ? 2 : 3)};
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/);
    const pendingCapture = capture(); // old /capture-status in flight, 503 held
    stopped503 = true;
    await slots(); // /status 503 latches Ended at tick 5
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
    await tick(); // fresh /world at tick 2 recovers
    assert.match(roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(roomElements));
    resolveCapture(); // pre-recovery 503 arrives late
    await pendingCapture;
    assert.match(roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(roomElements));
    await tick(); // replacement room continues at tick 3
    assert.match(roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(roomElements));
  }

  // Genuine replacement-room stop: room A ends at tick 5 with its
  // /capture-status 503 (A) held; room B's /world 200 at tick 2 (W) and
  // B's /status 503 from its subsequent stop (C) are also held. In every
  // completion order B's stop must latch Ended — B's evidence is about the
  // recovered room (issued after the recovery snapshot, tick 2 below A's
  // final 5), while A's held 503 must not end B. Once B's listener closes,
  // later polls stay Ended with roles disabled, never Live.
  for (const order of ['ACW', 'AWC', 'CAW', 'CWA', 'WAC', 'WCA']) {
    const counts = {}, hold = {};
    let listenerGone = false;
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => ({state: 'stopped', snapshot_tick: tick})});
    const {roomElements, tick, slots, capture} = makeRoom(async path => {
      if (listenerGone) throw new TypeError('fetch failed');
      const n = counts[path] = (counts[path] || 0) + 1;
      const delayed = (key, response) => new Promise(resolve => {
        hold[key] = () => resolve(response);
      });
      if (path === '/world') return n === 1
        ? {ok: true, status: 200, json: async () => worldAt(5)}
        : delayed('W', {ok: true, status: 200, json: async () => worldAt(2)});
      if (path === '/status') return n === 1
        ? {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})}
        : n === 2 ? stopAt(5) : delayed('C', stopAt(2));
      if (path === '/capture-status') return n === 1
        ? {ok: true, status: 200, json: async () => ({schema: 1, snapshot_tick: 5, eligible_tick: null, reason: 'awaiting_pair'})}
        : delayed('A', stopAt(5));
      return {ok: true, status: 200, json: async () => ({})};
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/);
    const pendingA = capture(); // A's /capture-status 503 held
    await slots(); // A's /status 503 latches Ended at tick 5
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
    const pendingW = tick(); // B's /world tick 2 held
    const pendingC = slots(); // B's /status 503 held
    const waiting = {A: pendingA, W: pendingW, C: pendingC};
    for (const letter of order) { hold[letter](); await waiting[letter]; }
    assert.equal(roomElements.status.textContent, stopped, order);
    assert.ok(rolesDisabled(roomElements), order);
    listenerGone = true; // B's listener closes after its stop
    for (let i = 0; i < 3; ++i) {
      await tick(); await slots(); await capture();
      assert.equal(roomElements.status.textContent, stopped, order);
      assert.ok(rolesDisabled(roomElements), order);
    }
  }

  // Termination-only latch at tick 0: a post-latch /world selects the old
  // staging room's tick 0 before it stops, then the confirming 503 is
  // delivered before the held snapshot. The snapshot was issued before
  // confirmation was received, so it must not revive the old room; a
  // snapshot issued after confirmation recovers into the fresh room.
  {
    let worldCalls = 0, statusCalls = 0, resolveWorld;
    const termination = {termination_schema: 1, kind: 'opg_paired_trial_termination',
      stage: 'staging', last_tick: 0, trace_sha256: 'a'.repeat(64), reason: 'graceful_stop'};
    const {roomElements, tick, slots} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        if (statusCalls === 2) return {ok: true, status: 200, json: async () => ({termination})};
        return {ok: false, status: 503, json: async () => ({state: 'stopped', snapshot_tick: 0})};
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      if (worldCalls === 2) return new Promise(resolve => {
        resolveWorld = () => resolve({ok: true, status: 200, json: async () => worldAt(0)});
      });
      return {ok: true, status: 200, json: async () => worldAt(0)};
    });
    await sleep(0);
    assert.equal(roomElements.status.textContent, 'Waiting · Watching the room at tick 0.');
    await slots(); // termination evidence latches Ended (no 503 yet)
    assert.equal(roomElements.status.textContent,
      'Ended · Room stopped cleanly before the trial started.');
    assert.ok(rolesDisabled(roomElements));
    const pendingTick = tick(); // /world issued post-latch, old tick 0 held
    await slots(); // confirming 503 delivered before the held snapshot
    resolveWorld();
    await pendingTick;
    assert.equal(roomElements.status.textContent,
      'Ended · Room stopped cleanly before the trial started.');
    assert.ok(rolesDisabled(roomElements));
    await tick(); // snapshot issued after confirmation: fresh staging room
    assert.equal(roomElements.status.textContent, 'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(roomElements));
  }

  // Final-tick reference: A is last displayed at tick 5 but its stop
  // reports snapshot_tick 8, so B at tick 7 is a restart and recovers.
  {
    let worldCalls = 0, stopped503 = false;
    const {roomElements, tick, slots} = makeRoom(async path => {
      if (path === '/status') return stopped503
        ? {ok: false, status: 503, json: async () => ({state: 'stopped', snapshot_tick: 8})}
        : {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      return {ok: true, status: 200, json: async () => worldAt(worldCalls === 1 ? 5 : 7)};
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/);
    stopped503 = true;
    await slots(); // A stops; final tick 8 supplied by /status
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
    await tick(); // B at tick 7 is below A's final 8: recovers
    assert.match(roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(roomElements));
  }

  // Timeout is not stop confirmation: on a termination-only latch a
  // post-Ended request timeout does not permit 0->0 recovery; a 503 does.
  {
    let statusCalls = 0;
    const termination = {termination_schema: 1, kind: 'opg_paired_trial_termination',
      stage: 'staging', last_tick: 0, trace_sha256: 'a'.repeat(64), reason: 'graceful_stop'};
    const {roomElements, tick, slots} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        if (statusCalls === 2) return {ok: true, status: 200, json: async () => ({termination})};
        if (statusCalls === 3) throw Object.assign(new Error('request timed out'), {name: 'AbortError'});
        return {ok: false, status: 503, json: async () => ({state: 'stopped', snapshot_tick: 0})};
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      return {ok: true, status: 200, json: async () => worldAt(0)};
    });
    await sleep(0);
    await slots(); // termination-only latch at tick 0
    assert.ok(rolesDisabled(roomElements));
    await slots(); // post-Ended timeout: not confirmation
    await tick(); // tick 0 after timeout only: latch holds
    assert.equal(roomElements.status.textContent,
      'Ended · Room stopped cleanly before the trial started.');
    assert.ok(rolesDisabled(roomElements));
    await slots(); // 503 confirms the stop
    await tick(); // fresh staging room at tick 0 recovers
    assert.equal(roomElements.status.textContent, 'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(roomElements));
  }

  // Listener closed after recovery: the page recovered into B at tick 2,
  // then B's listener closes with no 503. The next poll cycle latches
  // Ended with the outcome unconfirmed and disables roles.
  {
    let worldCalls = 0, stopped503 = false, listenerGone = false;
    const {roomElements, tick, slots} = makeRoom(async path => {
      if (listenerGone) throw new TypeError('fetch failed');
      if (path === '/status') return stopped503
        ? {ok: false, status: 503, json: async () => ({state: 'stopped', snapshot_tick: 5})}
        : {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      return {ok: true, status: 200, json: async () => worldAt(worldCalls === 1 ? 5 : 2)};
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/);
    stopped503 = true;
    await slots(); // A ends at tick 5
    assert.equal(roomElements.status.textContent, stopped);
    await tick(); // B recovers at tick 2
    assert.match(roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(roomElements));
    listenerGone = true; // B's listener closes; no 503 is delivered
    await tick();
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
    await tick(); // still Ended, never back to Live on a dead listener
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
  }

  // Equal-tick replacement stop, both delivery orders: A ends at tick 5;
  // B's /world selects tick 2 and a later-issued /status reports B stopped
  // at tick 5, equal to A's final tick. Request order postdates the
  // recovery snapshot, so B's stop latches Ended whichever response is
  // delivered first, with the same reference; a later room at tick 3
  // recovers in both orders.
  for (const order of ['503-first', 'world-first']) {
    let worldCalls = 0, statusCalls = 0, resolveWorld, resolveStatus;
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => ({state: 'stopped', snapshot_tick: tick})});
    const {ctx, roomElements, tick, slots} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        if (statusCalls === 2) return stopAt(5);
        return new Promise(resolve => {resolveStatus = () => resolve(stopAt(5));});
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      if (worldCalls === 2) return new Promise(resolve => {
        resolveWorld = () => resolve({ok: true, status: 200, json: async () => worldAt(2)});
      });
      return {ok: true, status: 200, json: async () => worldAt(worldCalls === 1 ? 5 : 3)};
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/);
    await slots(); // A ends at tick 5
    assert.equal(roomElements.status.textContent, stopped, order);
    const pendingWorld = tick(); // B's /world tick 2 held
    const pendingStatus = slots(); // B's /status 503 tick 5 held, issued later
    if (order === '503-first') {
      resolveStatus(); await pendingStatus;
      resolveWorld(); await pendingWorld;
    } else {
      resolveWorld(); await pendingWorld;
      resolveStatus(); await pendingStatus;
    }
    assert.equal(roomElements.status.textContent, stopped, order);
    assert.ok(rolesDisabled(roomElements), order);
    assert.equal(vm.runInContext('endedLastTick', ctx), 5, order);
    await tick(); // fresh room at tick 3 recovers in both orders
    assert.match(roomElements.status.textContent, /^Live/, order);
    assert.ok(rolesEnabled(roomElements), order);
  }

  // Conflicting queued stops, both delivery orders: A ends at tick 10;
  // stops reporting B's final ticks 4 and 7 queue while latched. Recovery
  // into B at tick 2 adjudicates all of them: the new reference is the
  // maximum qualifying final tick, 7, in either order, so a later room at
  // tick 8 stays Ended and one at tick 5 recovers, identically.
  for (const order of [[4, 7], [7, 4]]) {
    let worldCalls = 0, statusCalls = 0, captureCalls = 0;
    const hold = {};
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => ({state: 'stopped', snapshot_tick: tick})});
    const {ctx, roomElements, tick, slots, capture} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        if (statusCalls === 2) return stopAt(10);
        return new Promise(resolve => {hold[4] = () => resolve(stopAt(4));});
      }
      if (path === '/capture-status') {
        captureCalls++;
        if (captureCalls === 1) return {ok: true, status: 200,
          json: async () => ({schema: 1, snapshot_tick: 10, eligible_tick: null, reason: 'awaiting_pair'})};
        return new Promise(resolve => {hold[7] = () => resolve(stopAt(7));});
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      return {ok: true, status: 200, json: async () => worldAt([10, 2, 8, 5][worldCalls - 1])};
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/);
    await slots(); // A ends at tick 10
    assert.equal(roomElements.status.textContent, stopped, order.join(','));
    const pending = {4: slots(), 7: capture()}; // B stops at ticks 4 and 7, held
    for (const stopTick of order) {hold[stopTick](); await pending[stopTick];}
    assert.equal(roomElements.status.textContent, stopped, order.join(','));
    assert.ok(rolesDisabled(roomElements), order.join(','));
    await tick(); // B at tick 2: recovery adjudicates both queued stops
    assert.equal(roomElements.status.textContent, stopped, order.join(','));
    assert.ok(rolesDisabled(roomElements), order.join(','));
    assert.equal(vm.runInContext('endedLastTick', ctx), 7, order.join(','));
    await tick(); // tick 8 is at/after B's final 7: ambiguous, latch holds
    assert.equal(roomElements.status.textContent, stopped, order.join(','));
    assert.ok(rolesDisabled(roomElements), order.join(','));
    await tick(); // tick 5 is below B's final 7: fresh room recovers
    assert.match(roomElements.status.textContent, /^Live/, order.join(','));
    assert.ok(rolesEnabled(roomElements), order.join(','));
  }

  // Transient loss must not admit a pre-stop snapshot: on a termination-
  // only latch at tick 0 a connection reset is received, A's next tick-0
  // snapshot is held, then A's actual 503 is delivered. The 503 refreshes
  // stop confirmation, so the held snapshot (requested between the loss
  // and the 503) cannot revive the page; a snapshot requested after the
  // 503 recovers.
  {
    let worldCalls = 0, statusCalls = 0, resolveWorld;
    const termination = {termination_schema: 1, kind: 'opg_paired_trial_termination',
      stage: 'staging', last_tick: 0, trace_sha256: 'a'.repeat(64), reason: 'graceful_stop'};
    const {roomElements, tick, slots} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        if (statusCalls === 2) return {ok: true, status: 200, json: async () => ({termination})};
        if (statusCalls === 3) throw new TypeError('fetch failed');
        return {ok: false, status: 503, json: async () => ({state: 'stopped', snapshot_tick: 0})};
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      if (worldCalls === 2) return new Promise(resolve => {
        resolveWorld = () => resolve({ok: true, status: 200, json: async () => worldAt(0)});
      });
      return {ok: true, status: 200, json: async () => worldAt(0)};
    });
    await sleep(0);
    assert.equal(roomElements.status.textContent, 'Waiting · Watching the room at tick 0.');
    await slots(); // termination-only latch at tick 0
    assert.equal(roomElements.status.textContent,
      'Ended · Room stopped cleanly before the trial started.');
    assert.ok(rolesDisabled(roomElements));
    await slots(); // connection reset received: loss confirmation
    const pendingTick = tick(); // A's next tick-0 snapshot held
    await slots(); // A's actual 503 delivered after the snapshot was requested
    resolveWorld();
    await pendingTick; // pre-503 snapshot must not revive the page
    assert.equal(roomElements.status.textContent,
      'Ended · Room stopped cleanly before the trial started.');
    assert.ok(rolesDisabled(roomElements));
    await tick(); // snapshot requested after the 503: fresh staging room
    assert.equal(roomElements.status.textContent, 'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(roomElements));
  }

  // Delayed final tick: the page displays tick 5 and latches on a tickless
  // /world 503; an already-issued /status 503 then reports A's final tick
  // 8. The reference rises to 8, so B at tick 7 recovers. A stale report
  // below the displayed tick never lowers the reference.
  for (const [reported, expected] of [[8, 8], [3, 5]]) {
    let worldCalls = 0, statusCalls = 0, resolveStatus;
    const {ctx, roomElements, tick, slots} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        return new Promise(resolve => {
          resolveStatus = () => resolve({ok: false, status: 503,
            json: async () => ({state: 'stopped', snapshot_tick: reported})});
        });
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      if (worldCalls === 2) return {ok: false, status: 503, json: async () => ({state: 'stopped'})};
      return {ok: true, status: 200, json: async () => worldAt(
        worldCalls === 1 ? 5 : reported === 8 ? 7 : worldCalls === 3 ? 6 : 4)};
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/);
    const pendingStatus = slots(); // /status issued before the latch, held
    await tick(); // tickless /world 503 latches Ended at displayed tick 5
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
    assert.equal(vm.runInContext('endedLastTick', ctx), 5);
    resolveStatus(); // delayed /status reports the final tick
    await pendingStatus;
    assert.equal(roomElements.status.textContent, stopped);
    assert.equal(vm.runInContext('endedLastTick', ctx), expected);
    if (reported === 8) {
      await tick(); // B at tick 7 is below A's actual final 8: recovers
      assert.match(roomElements.status.textContent, /^Live/);
      assert.ok(rolesEnabled(roomElements));
    } else {
      await tick(); // tick 6 is at/after the displayed 5: latch holds
      assert.equal(roomElements.status.textContent, stopped);
      assert.ok(rolesDisabled(roomElements));
      await tick(); // tick 4 is a restart below 5: recovers
      assert.match(roomElements.status.textContent, /^Live/);
      assert.ok(rolesEnabled(roomElements));
    }
  }

  // Response-body error is not listener loss: after recovery into B, a
  // /status 200 whose body cannot be parsed and a /world 200 with the same
  // defect are protocol errors. The page stays Live with roles enabled and
  // the next good polls proceed normally.
  {
    let worldCalls = 0, statusCalls = 0;
    const bodyError = {ok: true, status: 200,
      json: async () => {throw new TypeError('body decoding failed');}};
    const {roomElements, tick, slots} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 2) return {ok: false, status: 503, json: async () => ({state: 'stopped', snapshot_tick: 5})};
        if (statusCalls === 3) return bodyError;
        return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      if (worldCalls === 3) return bodyError;
      return {ok: true, status: 200, json: async () => worldAt(worldCalls === 1 ? 5 : worldCalls === 2 ? 2 : 3)};
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/);
    await slots(); // A ends at tick 5
    assert.equal(roomElements.status.textContent, stopped);
    await tick(); // B recovers at tick 2
    assert.match(roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(roomElements));
    await slots(); // /status 200 with unparseable body: ignored, not loss
    assert.match(roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(roomElements));
    await slots(); // next good /status poll proceeds normally
    assert.equal(roomElements.slots.textContent,
      'Room · Car: unclaimed · Pedestrian: unclaimed');
    assert.match(roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(roomElements));
    await tick(); // /world 200 with unparseable body: ignored, stays Live
    assert.match(roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(roomElements));
    await tick(); // next good /world poll proceeds normally
    assert.match(roomElements.status.textContent, /^Live/);
    assert.equal(roomElements.tick.textContent, 'Map tick: 3');
    assert.ok(rolesEnabled(roomElements));
  }

  // Set-based adjudication, delivery order cannot change recovery: A
  // ends at tick 10; B's tick-2 snapshot and B's tick-4 stop are held.
  // Whichever arrives first, the snapshot and the stop are judged as a
  // set: B ended at tick 4, so the reference is 4, a room at tick 5
  // stays Ended, and a room at tick 3 recovers, identically.
  for (const order of ['snapshot-first', 'stop-first']) {
    let worldCalls = 0, statusCalls = 0, resolveWorld, resolveStop;
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => ({state: 'stopped', snapshot_tick: tick})});
    const {ctx, roomElements, tick, slots} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        if (statusCalls === 2) return stopAt(10);
        return new Promise(resolve => {resolveStop = () => resolve(stopAt(4));});
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      if (worldCalls === 2) return new Promise(resolve => {
        resolveWorld = () => resolve({ok: true, status: 200, json: async () => worldAt(2)});
      });
      return {ok: true, status: 200, json: async () => worldAt([10, 2, 5, 3][worldCalls - 1])};
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/);
    await slots(); // A ends at tick 10
    assert.equal(roomElements.status.textContent, stopped, order);
    const pendingWorld = tick(); // B's tick-2 snapshot held
    const pendingStop = slots(); // B's tick-4 stop held
    if (order === 'snapshot-first') {
      resolveWorld(); await pendingWorld;
      resolveStop(); await pendingStop;
    } else {
      resolveStop(); await pendingStop;
      resolveWorld(); await pendingWorld;
    }
    assert.equal(roomElements.status.textContent, stopped, order);
    assert.ok(rolesDisabled(roomElements), order);
    assert.equal(vm.runInContext('endedLastTick', ctx), 4, order);
    await tick(); // room at tick 5 is at/after B's final 4: stays Ended
    assert.equal(roomElements.status.textContent, stopped, order);
    assert.ok(rolesDisabled(roomElements), order);
    await tick(); // room at tick 3 is below 4: recovers
    assert.match(roomElements.status.textContent, /^Live/, order);
    assert.ok(rolesEnabled(roomElements), order);
  }

  // A third room's stop cannot block a valid recovery: B's tick-2
  // snapshot, B's tick-4 stop, and C's tick-7 stop are held. The chain
  // A(10) -> B ended 4 -> C ended 7 leaves reference 7 in either
  // delivery order, so D at tick 5 recovers identically. D reaching
  // tick 7 exactly is the tick-equality boundary: it cannot be told
  // apart from C, so the page stays Ended and needs a reload, in
  // either order.
  for (const [order, lastTick, recovers] of [
    ['snapshot-first', 5, true], ['stops-first', 5, true],
    ['snapshot-first', 7, false], ['stops-first', 7, false]]) {
    let worldCalls = 0, statusCalls = 0, captureCalls = 0;
    let resolveWorld, resolveB, resolveC;
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => ({state: 'stopped', snapshot_tick: tick})});
    const {ctx, roomElements, tick, slots, capture} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        if (statusCalls === 2) return stopAt(10);
        return new Promise(resolve => {resolveB = () => resolve(stopAt(4));});
      }
      if (path === '/capture-status') {
        captureCalls++;
        if (captureCalls === 1) return {ok: true, status: 200,
          json: async () => ({schema: 1, snapshot_tick: 10, eligible_tick: null, reason: 'awaiting_pair'})};
        return new Promise(resolve => {resolveC = () => resolve(stopAt(7));});
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      if (worldCalls === 2) return new Promise(resolve => {
        resolveWorld = () => resolve({ok: true, status: 200, json: async () => worldAt(2)});
      });
      return {ok: true, status: 200, json: async () => worldAt(worldCalls === 1 ? 10 : lastTick)};
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/);
    await slots(); // A ends at tick 10
    assert.equal(roomElements.status.textContent, stopped, order);
    const pendingWorld = tick(); // B's tick-2 snapshot held
    const pendingB = slots(); // B's tick-4 stop held
    const pendingC = capture(); // C's tick-7 stop held
    if (order === 'snapshot-first') {
      resolveWorld(); await pendingWorld;
      resolveB(); await pendingB;
      resolveC(); await pendingC;
    } else {
      resolveB(); await pendingB;
      resolveC(); await pendingC;
      resolveWorld(); await pendingWorld;
    }
    assert.equal(roomElements.status.textContent, stopped, order);
    assert.ok(rolesDisabled(roomElements), order);
    assert.equal(vm.runInContext('endedLastTick', ctx), 7, order);
    await tick(); // D's snapshot
    if (recovers) {
      assert.match(roomElements.status.textContent, /^Live/, order);
      assert.ok(rolesEnabled(roomElements), order);
    } else {
      assert.equal(roomElements.status.textContent, stopped, order);
      assert.ok(rolesDisabled(roomElements), order);
      assert.equal(vm.runInContext('endedLastTick', ctx), 7, order);
    }
  }

  // An older room's delayed stop cannot revive the current room: A's
  // /status final tick 10 is held across B's recovery. B reaches tick
  // 5, a transient fetch failure latches Ended, and A's delayed
  // response must not raise B's reference from 5 to 10. B's next
  // snapshot at tick 6 recovers as same-room continuation with the
  // reference unchanged. A different room at tick 6 after B genuinely
  // stopped at tick 5 does not recover.
  {
    let worldCalls = 0, statusCalls = 0, resolveA;
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => ({state: 'stopped', snapshot_tick: tick})});
    const {ctx, roomElements, tick, slots} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        return new Promise(resolve => {resolveA = () => resolve(stopAt(10));});
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      if (worldCalls === 2) return stopAt(8);
      if (worldCalls === 5) throw new TypeError('transient fetch failure');
      return {ok: true, status: 200, json: async () => worldAt([8, 8, 2, 5, 5, 6][worldCalls - 1])};
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/);
    const pendingA = slots(); // A's delayed final tick 10 held
    await tick(); // /world 503 latches A Ended at tick 8
    assert.equal(roomElements.status.textContent, stopped);
    await tick(); // B recovers at tick 2
    assert.match(roomElements.status.textContent, /^Live/);
    await tick(); // B reaches tick 5
    assert.equal(roomElements.tick.textContent, 'Map tick: 5');
    await tick(); // transient fetch failure latches Ended at 5
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
    assert.equal(vm.runInContext('endedLastTick', ctx), 5);
    resolveA(); await pendingA; // A's delayed tick 10 must not raise B's reference
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
    assert.equal(vm.runInContext('endedLastTick', ctx), 5);
    await tick(); // B at tick 6 recovers as same-room continuation
    assert.match(roomElements.status.textContent, /^Live/);
    assert.equal(roomElements.tick.textContent, 'Map tick: 6');
    assert.ok(rolesEnabled(roomElements));
  }
  {
    let worldCalls = 0, statusCalls = 0;
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => ({state: 'stopped', snapshot_tick: tick})});
    const {ctx, roomElements, tick, slots} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        return stopAt(5);
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      return {ok: true, status: 200, json: async () => worldAt([5, 2, 6][worldCalls - 1])};
    });
    await sleep(0);
    await slots(); // A ends at tick 5
    await tick(); // B recovers at tick 2
    assert.match(roomElements.status.textContent, /^Live/);
    await slots(); // B genuinely stops at tick 5
    assert.equal(roomElements.status.textContent, stopped);
    assert.equal(vm.runInContext('endedLastTick', ctx), 5);
    await tick(); // a different room at tick 6 cannot be told apart: stays Ended
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
  }

  // Intermittent loss cannot starve recovery: a failed /status
  // between a successful tick-0 /world request and its response is
  // contradicted by that response, so recovery completes instead of
  // every snapshot being invalidated in turn.
  {
    let worldCalls = 0, statusCalls = 0, resolveWorld;
    const {roomElements, tick, slots} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        if (statusCalls === 2) return {ok: false, status: 503, json: async () => ({state: 'stopped', snapshot_tick: 5})};
        throw new TypeError('transient fetch failure');
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      if (worldCalls === 1) return {ok: true, status: 200, json: async () => worldAt(5)};
      return new Promise(resolve => {
        resolveWorld = () => resolve({ok: true, status: 200, json: async () => worldAt(0)});
      });
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/);
    await slots(); // A ends at tick 5
    assert.equal(roomElements.status.textContent, stopped);
    let recovered = false;
    for (let cycle = 0; cycle < 4 && !recovered; cycle++) {
      const pendingWorld = tick(); // tick-0 snapshot request issued
      await slots(); // /status fails between request and response
      resolveWorld(); await pendingWorld;
      recovered = roomElements.status.textContent.startsWith('Waiting');
    }
    assert.ok(recovered, 'recovery completes despite intermittent loss');
    assert.ok(rolesEnabled(roomElements));
  }

  // A slow 503 body cannot temporarily re-enable roles: the 503
  // headers are recorded as stop evidence before the body is read, so
  // B's held snapshot completing while the body is still in flight
  // never enables roles, and the body rejecting afterward leaves the
  // page Ended.
  {
    let worldCalls = 0, statusCalls = 0, resolveWorld, rejectBody;
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => ({state: 'stopped', snapshot_tick: tick})});
    const {ctx, roomElements, tick, slots} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        if (statusCalls === 2) return stopAt(5);
        return {ok: false, status: 503,
          json: () => new Promise((resolve, reject) => {rejectBody = () => reject(new TypeError('body decoding failed'));})};
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      if (worldCalls === 2) return new Promise(resolve => {
        resolveWorld = () => resolve({ok: true, status: 200, json: async () => worldAt(2)});
      });
      return {ok: true, status: 200, json: async () => worldAt(5)};
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/);
    await slots(); // A ends at tick 5
    assert.equal(roomElements.status.textContent, stopped);
    const pendingWorld = tick(); // B's tick-2 snapshot held
    const pendingStatus = slots(); // 503 headers arrive, body held
    await sleep(0); // headers recorded before the body is read
    resolveWorld(); await pendingWorld;
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
    rejectBody(); await pendingStatus;
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
    // The tickless stop ends B; its final tick is unknown, so the
    // reference is B's last known tick, 2.
    assert.equal(vm.runInContext('endedLastTick', ctx), 2);
  }

  // 503 body delivery cannot change recovery: A is displayed at tick 5
  // and its 503 headers latch Ended; the held body reports A's final
  // tick 10. B's tick-7 snapshot recovers in either order — when the
  // body completes after the snapshot, the body receipt itself
  // re-adjudicates the set and applies the recovery it makes eligible,
  // with reference 10.
  for (const order of ['body-first', 'snapshot-first']) {
    let worldCalls = 0, statusCalls = 0, resolveBody;
    const {ctx, roomElements, tick, slots} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        return {ok: false, status: 503,
          json: () => new Promise(resolve => {resolveBody = () => resolve({state: 'stopped', snapshot_tick: 10});})};
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      return {ok: true, status: 200, json: async () => worldAt(worldCalls === 1 ? 5 : 7)};
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/, order);
    const pendingStatus = slots(); // 503 headers latch Ended at 5, body held
    await sleep(0);
    assert.equal(roomElements.status.textContent, stopped, order);
    assert.equal(vm.runInContext('endedLastTick', ctx), 5, order);
    if (order === 'body-first') {
      resolveBody(); await pendingStatus; // body raises the reference to 10
      assert.equal(roomElements.status.textContent, stopped, order);
      assert.equal(vm.runInContext('endedLastTick', ctx), 10, order);
      await tick(); // B at tick 7 is below 10: recovers
    } else {
      await tick(); // B at tick 7 against reference 5: still Ended
      assert.equal(roomElements.status.textContent, stopped, order);
      assert.ok(rolesDisabled(roomElements), order);
      resolveBody(); await pendingStatus; // body receipt applies recovery
    }
    assert.match(roomElements.status.textContent, /^Live/, order);
    assert.ok(rolesEnabled(roomElements), order);
    assert.equal(vm.runInContext('recovery.reference', ctx), 10, order);
    // Recovery redisplays B's held snapshot map in either order: the
    // tick readout shows tick 7 immediately, with no extra poll.
    assert.equal(roomElements.tick.textContent, 'Map tick: 7', order);
  }

  // Equal stops consume successive rooms, not a later room's snapshot:
  // A ends at 10; B and C each stop at 4, both stop requests issued and
  // completed before D's first snapshot at 3. The two stops imply two
  // intermediate rooms ending at 4, so D at tick 3 starts a third room
  // and recovers on its first snapshot.
  {
    let worldCalls = 0, statusCalls = 0, captureCalls = 0;
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => ({state: 'stopped', snapshot_tick: tick})});
    const {roomElements, tick, slots, capture} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        return stopAt(statusCalls === 2 ? 10 : 4);
      }
      if (path === '/capture-status') {
        captureCalls++;
        if (captureCalls === 1) return {ok: true, status: 200,
          json: async () => ({schema: 1, snapshot_tick: 10, eligible_tick: null, reason: 'awaiting_pair'})};
        return stopAt(4);
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      return {ok: true, status: 200, json: async () => worldAt(worldCalls === 1 ? 10 : 3)};
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/);
    await slots(); // A ends at tick 10
    assert.equal(roomElements.status.textContent, stopped);
    await slots(); // B stops at tick 4
    await capture(); // C stops at tick 4
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
    await tick(); // D's first snapshot at tick 3: recovers immediately
    assert.match(roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(roomElements));
  }

  // Loss contradiction is evaluated at snapshot body completion: a
  // settled room at tick 5 latches on connection loss; /world returns
  // 200 headers, /status then fails, and the /world body completes at
  // tick 0. The body completion contradicts the loss even though the
  // headers arrived before it, so recovery completes on the first
  // completed body instead of starving across repetitions.
  {
    let worldCalls = 0, statusCalls = 0, resolveBody;
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => ({state: 'stopped', snapshot_tick: tick})});
    const {roomElements, tick, slots} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        if (statusCalls === 2) return stopAt(10);
        throw new TypeError('transient fetch failure');
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      if (worldCalls === 4) throw new TypeError('transient fetch failure');
      if (worldCalls >= 5) return {ok: true, status: 200,
        json: () => new Promise(resolve => {resolveBody = () => resolve(worldAt(0));})};
      return {ok: true, status: 200, json: async () => worldAt([10, 2, 5][worldCalls - 1])};
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/);
    await slots(); // A ends at tick 10
    await tick(); // B recovers at tick 2
    assert.match(roomElements.status.textContent, /^Live/);
    await tick(); // B reaches tick 5 and settles
    assert.equal(roomElements.tick.textContent, 'Map tick: 5');
    await tick(); // connection loss latches B Ended at 5
    assert.equal(roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(roomElements));
    let recoveredAt = -1;
    for (let cycle = 0; cycle < 3 && recoveredAt < 0; cycle++) {
      const pendingWorld = tick(); // /world 200 headers arrive, body held
      await sleep(0);
      await slots(); // /status fails after the headers, before the body
      resolveBody(); await pendingWorld; // body completes at tick 0
      if (roomElements.status.textContent.startsWith('Waiting')) recoveredAt = cycle;
    }
    assert.equal(recoveredAt, 0, 'first completed snapshot body contradicts the loss');
    assert.ok(rolesEnabled(roomElements));
  }

  // 503 confirmation is generation-scoped: B is latched by termination
  // evidence alone, a tick-0 snapshot is buffered without recovering,
  // a connection failure follows, and then A's delayed /capture-status
  // 503 arrives. A's older-generation 503 neither confirms the stop
  // nor authorizes the buffered snapshot: the page stays Ended until
  // a snapshot body completes after the loss. A current-generation
  // 503 does confirm, and recovery then proceeds.
  {
    let worldCalls = 0, statusCalls = 0, captureCalls = 0, resolveA;
    const termination = {termination_schema: 1, kind: 'opg_paired_trial_termination',
      stage: 'started', last_tick: 5, trace_sha256: 'a'.repeat(64), reason: 'graceful_stop'};
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => ({state: 'stopped', snapshot_tick: tick})});
    const {ctx, roomElements, tick, slots, capture} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        if (statusCalls === 2) return stopAt(10);
        if (statusCalls === 3) return {ok: true, status: 200, json: async () => ({termination})};
        throw new TypeError('transient fetch failure');
      }
      if (path === '/capture-status') {
        captureCalls++;
        if (captureCalls === 1) return {ok: true, status: 200,
          json: async () => ({schema: 1, snapshot_tick: 10, eligible_tick: null, reason: 'awaiting_pair'})};
        return new Promise(resolve => {resolveA = () => resolve(stopAt(10));});
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      return {ok: true, status: 200, json: async () => worldAt([10, 2, 5, 0, 0][worldCalls - 1])};
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/);
    const pendingA = capture(); // A's /capture-status 503 held (older generation)
    await slots(); // A ends at tick 10
    assert.equal(roomElements.status.textContent, stopped);
    await tick(); // B recovers at tick 2
    assert.match(roomElements.status.textContent, /^Live/);
    await tick(); // B reaches tick 5 and settles
    assert.equal(roomElements.tick.textContent, 'Map tick: 5');
    await slots(); // B's termination evidence latches Ended, unconfirmed
    assert.equal(roomElements.status.textContent, 'Ended · Room stopped cleanly.');
    assert.ok(rolesDisabled(roomElements));
    await tick(); // tick-0 snapshot buffered: no confirmation, stays Ended
    assert.equal(roomElements.status.textContent, 'Ended · Room stopped cleanly.');
    assert.ok(rolesDisabled(roomElements));
    await slots(); // connection failure after the snapshot body completed
    resolveA(); await pendingA; // A's delayed 503 must not confirm B's stop
    assert.equal(roomElements.status.textContent, 'Ended · Room stopped cleanly.');
    assert.ok(rolesDisabled(roomElements));
    assert.equal(vm.runInContext('episode.confirmed503', ctx), false);
    assert.equal(vm.runInContext('endedLastTick', ctx), 5);
    await tick(); // snapshot body after the loss contradicts it: recovers
    assert.equal(roomElements.status.textContent, 'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(roomElements));
  }
  {
    let worldCalls = 0, statusCalls = 0;
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => ({state: 'stopped', snapshot_tick: tick})});
    const {roomElements, tick, slots} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        return stopAt(statusCalls === 2 ? 10 : 5);
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      if (worldCalls === 4) throw new TypeError('transient fetch failure');
      return {ok: true, status: 200, json: async () => worldAt([10, 2, 5, 5, 0][worldCalls - 1])};
    });
    await sleep(0);
    await slots(); // A ends at tick 10
    await tick(); // B recovers at tick 2
    await tick(); // B reaches tick 5 and settles
    await tick(); // connection loss latches B Ended at 5
    assert.equal(roomElements.status.textContent, stopped);
    await slots(); // B's own 503 confirms the stop (current generation)
    assert.equal(roomElements.status.textContent, stopped);
    await tick(); // fresh room at tick 0 recovers
    assert.equal(roomElements.status.textContent, 'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(roomElements));
  }

  // A delayed stop requested before the replacement room's first
  // snapshot belongs to the ended room: A displays tick 10 and
  // latches on a tickless 503; a /capture-status request issued
  // before B's first snapshot still hits A and reports final tick
  // 12. The pre-B request raises A's final tick and must not end B:
  // B recovers and stays Live in either delivery order.
  for (const order of ['stop-first', 'snapshot-first']) {
    let worldCalls = 0, statusCalls = 0, captureCalls = 0;
    let resolveCapture, resolveWorld;
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => ({state: 'stopped', snapshot_tick: tick})});
    const {ctx, roomElements, tick, slots, capture} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        return {ok: false, status: 503, json: async () => ({})}; // tickless
      }
      if (path === '/capture-status') {
        captureCalls++;
        if (captureCalls === 1) return {ok: true, status: 200,
          json: async () => ({schema: 1, snapshot_tick: 10, eligible_tick: null, reason: 'awaiting_pair'})};
        return new Promise(resolve => {resolveCapture = () => resolve(stopAt(12));});
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      if (worldCalls === 2) return new Promise(resolve => {
        resolveWorld = () => resolve({ok: true, status: 200, json: async () => worldAt(2)});
      });
      return {ok: true, status: 200, json: async () => worldAt(worldCalls === 1 ? 10 : 2)};
    });
    await sleep(0);
    assert.match(roomElements.status.textContent, /^Live/, order);
    assert.equal(roomElements.tick.textContent, 'Map tick: 10', order);
    await slots(); // tickless 503 latches A Ended at displayed tick 10
    assert.equal(roomElements.status.textContent, stopped, order);
    assert.equal(vm.runInContext('endedLastTick', ctx), 10, order);
    const pendingCapture = capture(); // pre-B request, still hits A
    const pendingWorld = tick(); // B's first snapshot at tick 2 held
    if (order === 'stop-first') {
      resolveCapture(); await pendingCapture; // A reports final tick 12
      assert.equal(roomElements.status.textContent, stopped, order);
      resolveWorld(); await pendingWorld;
    } else {
      resolveWorld(); await pendingWorld; // B recovers first
      assert.match(roomElements.status.textContent, /^Live/, order);
      resolveCapture(); await pendingCapture; // delayed A stop must not end B
    }
    assert.match(roomElements.status.textContent, /^Live/, order);
    assert.equal(roomElements.tick.textContent, 'Map tick: 2', order);
    assert.ok(rolesEnabled(roomElements), order);
    assert.equal(vm.runInContext('endedLastTick', ctx), null, order);
  }

  // Confirmation is scoped per room: A ends at tick 10, B
  // provisionally recovers at tick 2, and a fetch reset latches B
  // Ended before it settles. B's stop poll is issued, then a tick-0
  // snapshot is requested. B's 503 at tick 2 governs the next
  // recovery — A's earlier confirmation does not — so the tick-0
  // snapshot requested before B's 503 receipt cannot recover in
  // either delivery order; the next snapshot does.
  for (const order of ['503-first', 'snapshot-first']) {
    let worldCalls = 0, statusCalls = 0, captureCalls = 0;
    let resolveStop, resolveWorld;
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => ({state: 'stopped', snapshot_tick: tick})});
    const {roomElements, tick, slots, capture} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        if (statusCalls === 2) return stopAt(10);
        throw new TypeError('fetch reset');
      }
      if (path === '/capture-status') {
        captureCalls++;
        if (captureCalls === 1) return {ok: true, status: 200,
          json: async () => ({schema: 1, snapshot_tick: 10, eligible_tick: null, reason: 'awaiting_pair'})};
        return new Promise(resolve => {resolveStop = () => resolve(stopAt(2));});
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      if (worldCalls === 3) return new Promise(resolve => {
        resolveWorld = () => resolve({ok: true, status: 200, json: async () => worldAt(0)});
      });
      return {ok: true, status: 200, json: async () => worldAt([10, 2, 0, 0][worldCalls - 1])};
    });
    await sleep(0);
    await slots(); // A ends at tick 10
    assert.equal(roomElements.status.textContent, stopped, order);
    await tick(); // B provisionally recovers at tick 2
    assert.match(roomElements.status.textContent, /^Live/, order);
    await slots(); // fetch reset latches B Ended before it settles
    assert.equal(roomElements.status.textContent, stopped, order);
    assert.ok(rolesDisabled(roomElements), order);
    const pendingStop = capture(); // B's stop poll issued
    const pendingWorld = tick(); // tick-0 snapshot requested before B's 503
    if (order === '503-first') {
      resolveStop(); await pendingStop; // B's 503 at tick 2 delivered
      assert.equal(roomElements.status.textContent, stopped, order);
      resolveWorld(); await pendingWorld; // pre-503 snapshot cannot recover
    } else {
      resolveWorld(); await pendingWorld;
      // Mid-sequence: B's stop poll is still outstanding, so the
      // pre-503 snapshot must not enable roles even transiently.
      assert.equal(roomElements.status.textContent, stopped, order);
      assert.ok(rolesDisabled(roomElements), order);
      resolveStop(); await pendingStop; // B's 503 re-adjudicates the set
    }
    assert.equal(roomElements.status.textContent, stopped, order);
    assert.ok(rolesDisabled(roomElements), order);
    await tick(); // snapshot requested after B's 503 recovers
    assert.equal(roomElements.status.textContent, 'Waiting · Watching the room at tick 0.', order);
    assert.equal(roomElements.tick.textContent, 'Map tick: 0', order);
    assert.ok(rolesEnabled(roomElements), order);
  }

  // A repeated 503 never revokes an existing confirmation: A
  // confirms its stop at tick 10, another poll to A is issued, then
  // B's tick-2 snapshot is requested. The repeat 503 also reports
  // tick 10; confirmation is monotonic per room, so B recovers and
  // stays Live in either delivery order.
  for (const order of ['repeat-first', 'snapshot-first']) {
    let worldCalls = 0, statusCalls = 0, captureCalls = 0;
    let resolveRepeat, resolveWorld;
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => ({state: 'stopped', snapshot_tick: tick})});
    const {roomElements, tick, slots, capture} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        return stopAt(10);
      }
      if (path === '/capture-status') {
        captureCalls++;
        if (captureCalls === 1) return {ok: true, status: 200,
          json: async () => ({schema: 1, snapshot_tick: 10, eligible_tick: null, reason: 'awaiting_pair'})};
        return new Promise(resolve => {resolveRepeat = () => resolve(stopAt(10));});
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      if (worldCalls === 2) return new Promise(resolve => {
        resolveWorld = () => resolve({ok: true, status: 200, json: async () => worldAt(2)});
      });
      return {ok: true, status: 200, json: async () => worldAt(worldCalls === 1 ? 10 : 2)};
    });
    await sleep(0);
    await slots(); // A confirms its stop at tick 10
    assert.equal(roomElements.status.textContent, stopped, order);
    const pendingRepeat = capture(); // repeat poll to A issued
    const pendingWorld = tick(); // B's tick-2 snapshot requested
    if (order === 'repeat-first') {
      resolveRepeat(); await pendingRepeat;
      assert.equal(roomElements.status.textContent, stopped, order);
      resolveWorld(); await pendingWorld;
    } else {
      resolveWorld(); await pendingWorld;
      assert.match(roomElements.status.textContent, /^Live/, order);
      resolveRepeat(); await pendingRepeat; // repeat must not relatch B
    }
    assert.match(roomElements.status.textContent, /^Live/, order);
    assert.equal(roomElements.tick.textContent, 'Map tick: 2', order);
    assert.ok(rolesEnabled(roomElements), order);
  }

  // An older room's tickless 503 never confirms a later room's
  // stop: after A confirms at tick 10, a second poll to A is issued
  // and B recovers at tick 2. B ends on termination evidence alone.
  // A's tickless 503, delivered either before or after B's
  // termination, is retired once adjudication has advanced past
  // A's stop, so the next tick-0 snapshot stays Ended until B's
  // own 503 confirms B's stop.
  for (const order of ['tickless-first', 'termination-first']) {
    let worldCalls = 0, statusCalls = 0, captureCalls = 0;
    let resolveTickless, resolveTerm;
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => tick === undefined ? {} : ({state: 'stopped', snapshot_tick: tick})});
    const termination = {termination_schema: 1, kind: 'opg_paired_trial_termination',
      stage: 'started', last_tick: 2, trace_sha256: 'a'.repeat(64), reason: 'graceful_stop'};
    const {roomElements, tick, slots, capture} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        if (statusCalls === 2) return stopAt(10);
        return new Promise(resolve => {resolveTerm = () => resolve({ok: true, status: 200, json: async () => ({termination})});});
      }
      if (path === '/capture-status') {
        captureCalls++;
        if (captureCalls === 1) return {ok: true, status: 200,
          json: async () => ({schema: 1, snapshot_tick: 10, eligible_tick: null, reason: 'awaiting_pair'})};
        if (captureCalls === 2) return new Promise(resolve => {resolveTickless = () => resolve(stopAt());});
        return stopAt(2);
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      return {ok: true, status: 200, json: async () => worldAt([10, 2, 0, 0][worldCalls - 1])};
    });
    await sleep(0);
    await slots(); // A confirms its stop at tick 10
    assert.equal(roomElements.status.textContent, stopped, order);
    const pendingTickless = capture(); // second poll to A issued
    await tick(); // B recovers at tick 2
    assert.match(roomElements.status.textContent, /^Live/, order);
    const pendingTerm = slots(); // B's termination evidence issued
    if (order === 'tickless-first') {
      resolveTickless(); await pendingTickless; // A's tickless 503: retired
      assert.match(roomElements.status.textContent, /^Live/, order);
      assert.ok(rolesEnabled(roomElements), order);
      resolveTerm(); await pendingTerm; // B ends on termination alone
    } else {
      resolveTerm(); await pendingTerm;
      assert.match(roomElements.status.textContent, /^Ended/, order);
      resolveTickless(); await pendingTickless; // A's tickless 503: retired
    }
    assert.match(roomElements.status.textContent, /^Ended/, order);
    assert.ok(rolesDisabled(roomElements), order);
    await tick(); // tick 0: A's tickless receipt cannot confirm B's stop
    assert.match(roomElements.status.textContent, /^Ended/, order);
    assert.ok(rolesDisabled(roomElements), order);
    await capture(); // B's own 503 at tick 2
    assert.match(roomElements.status.textContent, /^Ended/, order);
    await tick(); // snapshot after B's own confirmation recovers
    assert.equal(roomElements.status.textContent, 'Waiting · Watching the room at tick 0.', order);
    assert.ok(rolesEnabled(roomElements), order);
  }

  // Equal stops, candidate requested before either 503 header
  // arrives: A ends at tick 10, two polls reporting stops at tick
  // 4 are issued, then the candidate is requested. The stops'
  // tick evidence qualifies as two implied rooms ending at 4, so
  // a candidate at tick 3 recovers and one at tick 4 stays Ended
  // in all six delivery orders.
  for (const order of ['XYS', 'XSY', 'YXS', 'YSX', 'SXY', 'SYX']) {
    for (const freshTick of [3, 4]) {
      let worldCalls = 0, statusCalls = 0, captureCalls = 0;
      let resolveX, resolveY, resolveS;
      const stopAt = tick => ({ok: false, status: 503,
        json: async () => ({state: 'stopped', snapshot_tick: tick})});
      const {ctx, roomElements, tick, slots, capture} = makeRoom(async path => {
        if (path === '/status') {
          statusCalls++;
          if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
          if (statusCalls === 2) return stopAt(10);
          return new Promise(resolve => {resolveX = () => resolve(stopAt(4));});
        }
        if (path === '/capture-status') {
          captureCalls++;
          if (captureCalls === 1) return {ok: true, status: 200,
            json: async () => ({schema: 1, snapshot_tick: 10, eligible_tick: null, reason: 'awaiting_pair'})};
          return new Promise(resolve => {resolveY = () => resolve(stopAt(4));});
        }
        if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
        worldCalls++;
        if (worldCalls === 2) return new Promise(resolve => {
          resolveS = () => resolve({ok: true, status: 200, json: async () => worldAt(freshTick)});
        });
        return {ok: true, status: 200, json: async () => worldAt(10)};
      });
      await sleep(0);
      await slots(); // A ends at tick 10
      assert.equal(roomElements.status.textContent, stopped, order);
      const pending = {X: slots(), Y: capture(), S: tick()};
      const deliver = {X: async () => {resolveX(); await pending.X;},
        Y: async () => {resolveY(); await pending.Y;},
        S: async () => {resolveS(); await pending.S;}};
      for (const key of order) await deliver[key]();
      if (freshTick === 3) {
        assert.match(roomElements.status.textContent, /^Live/, order);
        assert.ok(rolesEnabled(roomElements), order);
      } else {
        assert.equal(roomElements.status.textContent, stopped, order);
        assert.ok(rolesDisabled(roomElements), order);
        assert.equal(vm.runInContext('endedLastTick', ctx), 4, order);
      }
    }
  }

  // An older room's tickless 503 delivered before the replacement
  // recovers is still spent for later rooms: A's repeat tickless
  // 503 arrives before B's tick-2 recovery — its body completing
  // either before that recovery or only after B ends on
  // termination evidence alone. Eligibility is decided at
  // adjudication time against B's start boundary, so the tick-0
  // snapshot after B's termination stays Ended in both body
  // timings until B's own 503 confirms B's stop.
  for (const order of ['body-before-recovery', 'body-after-B-ends']) {
    let worldCalls = 0, statusCalls = 0, captureCalls = 0;
    let resolveHeaders, resolveBody;
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => ({state: 'stopped', snapshot_tick: tick})});
    const termination = {termination_schema: 1, kind: 'opg_paired_trial_termination',
      stage: 'started', last_tick: 2, trace_sha256: 'a'.repeat(64), reason: 'graceful_stop'};
    const {roomElements, tick, slots, capture} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        if (statusCalls === 2) return stopAt(10);
        return {ok: true, status: 200, json: async () => ({termination})};
      }
      if (path === '/capture-status') {
        captureCalls++;
        if (captureCalls === 1) return {ok: true, status: 200,
          json: async () => ({schema: 1, snapshot_tick: 10, eligible_tick: null, reason: 'awaiting_pair'})};
        if (captureCalls === 2) return new Promise(resolve => {
          resolveHeaders = () => resolve({ok: false, status: 503,
            json: () => new Promise(bodyResolve => {resolveBody = () => bodyResolve({});})});
        });
        return stopAt(2);
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      return {ok: true, status: 200, json: async () => worldAt([10, 2, 0, 0][worldCalls - 1])};
    });
    await sleep(0);
    await slots(); // A confirms its stop at tick 10
    assert.equal(roomElements.status.textContent, stopped, order);
    const pendingTickless = capture(); // A's repeat tickless 503 issued
    resolveHeaders(); await sleep(0); // headers arrive before B recovers
    assert.equal(roomElements.status.textContent, stopped, order);
    assert.ok(rolesDisabled(roomElements), order);
    if (order === 'body-before-recovery') {
      resolveBody(); await pendingTickless; // tickless body completes
      assert.equal(roomElements.status.textContent, stopped, order);
    }
    await tick(); // B recovers at tick 2
    assert.match(roomElements.status.textContent, /^Live/, order);
    assert.ok(rolesEnabled(roomElements), order);
    await slots(); // B ends on termination evidence alone
    assert.match(roomElements.status.textContent, /^Ended/, order);
    assert.ok(rolesDisabled(roomElements), order);
    if (order === 'body-after-B-ends') {
      resolveBody(); await pendingTickless; // A's body completes after B ends
      assert.match(roomElements.status.textContent, /^Ended/, order);
      assert.ok(rolesDisabled(roomElements), order);
    }
    await tick(); // tick 0: A's tickless receipt cannot confirm B's stop
    assert.match(roomElements.status.textContent, /^Ended/, order);
    assert.ok(rolesDisabled(roomElements), order);
    await capture(); // B's own 503 at tick 2
    assert.match(roomElements.status.textContent, /^Ended/, order);
    await tick(); // snapshot after B's own confirmation recovers
    assert.equal(roomElements.status.textContent, 'Waiting · Watching the room at tick 0.', order);
    assert.ok(rolesEnabled(roomElements), order);
  }

  // The outstanding-poll deferral does not depend on issue order:
  // B's fetch reset latches Ended, the tick-0 snapshot is requested
  // first, and B's stop poll is issued second while the snapshot
  // is pending. Delivering the snapshot before B's 503 — or after
  // its headers but before its body — keeps both roles disabled
  // at every mid-sequence step; the next snapshot after B's 503
  // recovers.
  for (const order of ['snapshot-first', 'headers-first']) {
    let worldCalls = 0, statusCalls = 0, captureCalls = 0;
    let resolveHeaders, resolveBody, resolveWorld;
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => ({state: 'stopped', snapshot_tick: tick})});
    const {roomElements, tick, slots, capture} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        if (statusCalls === 2) return stopAt(10);
        throw new TypeError('fetch reset');
      }
      if (path === '/capture-status') {
        captureCalls++;
        if (captureCalls === 1) return {ok: true, status: 200,
          json: async () => ({schema: 1, snapshot_tick: 10, eligible_tick: null, reason: 'awaiting_pair'})};
        return new Promise(resolve => {
          resolveHeaders = () => resolve({ok: false, status: 503,
            json: () => new Promise(bodyResolve => {
              resolveBody = () => bodyResolve({state: 'stopped', snapshot_tick: 2});
            })});
        });
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      if (worldCalls === 3) return new Promise(resolve => {
        resolveWorld = () => resolve({ok: true, status: 200, json: async () => worldAt(0)});
      });
      return {ok: true, status: 200, json: async () => worldAt([10, 2, 0, 0][worldCalls - 1])};
    });
    await sleep(0);
    await slots(); // A ends at tick 10
    await tick(); // B provisionally recovers at tick 2
    assert.match(roomElements.status.textContent, /^Live/, order);
    await slots(); // fetch reset latches B Ended before it settles
    assert.equal(roomElements.status.textContent, stopped, order);
    const pendingWorld = tick(); // tick-0 snapshot requested first
    const pendingStop = capture(); // B's stop poll issued second
    if (order === 'snapshot-first') {
      resolveWorld(); await pendingWorld;
      // Mid-sequence: the poll issued after the snapshot is still
      // outstanding, so the snapshot must not enable roles.
      assert.equal(roomElements.status.textContent, stopped, order);
      assert.ok(rolesDisabled(roomElements), order);
      resolveHeaders(); await sleep(0); // B's 503 headers arrive
      assert.equal(roomElements.status.textContent, stopped, order);
      assert.ok(rolesDisabled(roomElements), order);
    } else {
      resolveHeaders(); await sleep(0); // B's 503 headers arrive first
      assert.equal(roomElements.status.textContent, stopped, order);
      resolveWorld(); await pendingWorld;
      // Mid-sequence: the snapshot predates B's confirmation and
      // the 503 body is still pending, so roles stay disabled.
      assert.equal(roomElements.status.textContent, stopped, order);
      assert.ok(rolesDisabled(roomElements), order);
    }
    resolveBody(); await pendingStop; // B's 503 body reports tick 2
    assert.equal(roomElements.status.textContent, stopped, order);
    assert.ok(rolesDisabled(roomElements), order);
    await tick(); // snapshot requested after B's 503 recovers
    assert.equal(roomElements.status.textContent, 'Waiting · Watching the room at tick 0.', order);
    assert.ok(rolesEnabled(roomElements), order);
  }

  // A benign poll settling re-adjudicates a held snapshot: B's
  // fetch reset latches Ended, a capture-status poll is issued,
  // then the tick-0 snapshot is requested. When the snapshot is
  // delivered first it is held while the poll is outstanding, and
  // recovery applies the moment the poll settles with a valid
  // 200 — no fresh snapshot needed. Delivering the 200 first lets
  // the snapshot recover on its own delivery, identically.
  for (const order of ['snapshot-first', 'poll-first']) {
    let worldCalls = 0, statusCalls = 0, captureCalls = 0;
    let resolvePoll, resolveWorld;
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => ({state: 'stopped', snapshot_tick: tick})});
    const {roomElements, tick, slots, capture} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        if (statusCalls === 2) return stopAt(10);
        throw new TypeError('fetch reset');
      }
      if (path === '/capture-status') {
        captureCalls++;
        if (captureCalls === 1) return {ok: true, status: 200,
          json: async () => ({schema: 1, snapshot_tick: 10, eligible_tick: null, reason: 'awaiting_pair'})};
        return new Promise(resolve => {
          resolvePoll = () => resolve({ok: true, status: 200,
            json: async () => ({schema: 1, snapshot_tick: 2, eligible_tick: null, reason: 'awaiting_pair'})});
        });
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      if (worldCalls === 3) return new Promise(resolve => {
        resolveWorld = () => resolve({ok: true, status: 200, json: async () => worldAt(0)});
      });
      return {ok: true, status: 200, json: async () => worldAt([10, 2, 0][worldCalls - 1])};
    });
    await sleep(0);
    await slots(); // A ends at tick 10
    await tick(); // B provisionally recovers at tick 2
    assert.match(roomElements.status.textContent, /^Live/, order);
    await slots(); // fetch reset latches B Ended before it settles
    assert.equal(roomElements.status.textContent, stopped, order);
    const pendingPoll = capture(); // benign capture-status poll issued
    const pendingWorld = tick(); // tick-0 snapshot requested after it
    if (order === 'snapshot-first') {
      resolveWorld(); await pendingWorld;
      // Mid-sequence: held while the poll is outstanding.
      assert.equal(roomElements.status.textContent, stopped, order);
      assert.ok(rolesDisabled(roomElements), order);
      resolvePoll(); await pendingPoll; // valid 200 settles the blocker
      // Recovery applies on settle, with no fresh snapshot.
      assert.equal(roomElements.status.textContent, 'Waiting · Watching the room at tick 0.', order);
      assert.equal(roomElements.tick.textContent, 'Map tick: 0', order);
      assert.ok(rolesEnabled(roomElements), order);
    } else {
      resolvePoll(); await pendingPoll; // valid 200 first
      assert.equal(roomElements.status.textContent, stopped, order);
      resolveWorld(); await pendingWorld;
      assert.equal(roomElements.status.textContent, 'Waiting · Watching the room at tick 0.', order);
      assert.equal(roomElements.tick.textContent, 'Map tick: 0', order);
      assert.ok(rolesEnabled(roomElements), order);
    }
  }

  // Equal stops with split headers and bodies, all 30 valid
  // delivery orders, asserted at every mid-sequence step: A ends
  // at tick 10; two polls that will report tick-4 stops and the
  // candidate are issued (headers H/J, bodies X/Y, snapshot S).
  // While a later stop's body is still in flight the candidate
  // holds Ended with roles disabled — at tick 4 it never goes
  // Live in any order, and at tick 3 it recovers only once both
  // bodies have settled and the snapshot has been delivered.
  {
    const orders = (prefix = '', rest = ['H', 'X', 'J', 'Y', 'S']) => rest.length
      ? rest.flatMap(key => (key === 'X' && !prefix.includes('H')
        || key === 'Y' && !prefix.includes('J')) ? []
        : orders(prefix + key, rest.filter(other => other !== key)))
      : [prefix];
    assert.equal(orders().length, 30);
    for (const freshTick of [3, 4]) {
      for (const order of orders()) {
        let worldCalls = 0, statusCalls = 0, captureCalls = 0;
        let resolveH, resolveJ, resolveX, resolveY, resolveS;
        const stopAt = tick => ({ok: false, status: 503,
          json: async () => ({state: 'stopped', snapshot_tick: tick})});
        const {ctx, roomElements, tick, slots, capture} = makeRoom(async path => {
          if (path === '/status') {
            statusCalls++;
            if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
            if (statusCalls === 2) return stopAt(10);
            return new Promise(resolve => {
              resolveH = () => resolve({ok: false, status: 503,
                json: () => new Promise(bodyResolve => {
                  resolveX = () => bodyResolve({state: 'stopped', snapshot_tick: 4});
                })});
            });
          }
          if (path === '/capture-status') {
            captureCalls++;
            if (captureCalls === 1) return {ok: true, status: 200,
              json: async () => ({schema: 1, snapshot_tick: 10, eligible_tick: null, reason: 'awaiting_pair'})};
            return new Promise(resolve => {
              resolveJ = () => resolve({ok: false, status: 503,
                json: () => new Promise(bodyResolve => {
                  resolveY = () => bodyResolve({state: 'stopped', snapshot_tick: 4});
                })});
            });
          }
          if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
          worldCalls++;
          if (worldCalls === 2) return new Promise(resolve => {
            resolveS = () => resolve({ok: true, status: 200, json: async () => worldAt(freshTick)});
          });
          return {ok: true, status: 200, json: async () => worldAt(10)};
        });
        await sleep(0);
        await slots(); // A ends at tick 10
        assert.equal(roomElements.status.textContent, stopped, order);
        const pendingX = slots(), pendingY = capture(), pendingS = tick();
        const settled = {X: false, Y: false, S: false};
        const deliver = {
          H: async () => {resolveH(); await sleep(0);},
          J: async () => {resolveJ(); await sleep(0);},
          X: async () => {resolveX(); await pendingX; settled.X = true;},
          Y: async () => {resolveY(); await pendingY; settled.Y = true;},
          S: async () => {resolveS(); await pendingS; settled.S = true;}};
        for (const key of order) {
          await deliver[key]();
          const label = `${order} tick ${freshTick} after ${key}`;
          if (freshTick === 3 && settled.X && settled.Y && settled.S) {
            assert.match(roomElements.status.textContent, /^Live/, label);
            assert.ok(rolesEnabled(roomElements), label);
          } else {
            // Mid-sequence: never Live while a stop body is in
            // flight, and tick 4 stays Ended at every step.
            assert.equal(roomElements.status.textContent, stopped, label);
            assert.ok(rolesDisabled(roomElements), label);
          }
        }
        if (freshTick === 3) {
          assert.match(roomElements.status.textContent, /^Live/, order);
          assert.ok(rolesEnabled(roomElements), order);
        } else {
          assert.equal(roomElements.status.textContent, stopped, order);
          assert.ok(rolesDisabled(roomElements), order);
          assert.equal(vm.runInContext('endedLastTick', ctx), 4, order);
        }
      }
    }
  }

  // An implied room's termination-only stop needs its own
  // confirmation: A confirms its stop at tick 10, A's repeat
  // tickless 503 completes, then B's termination-only response at
  // tick 4 arrives before any B snapshot. The implied stop
  // changes the reference and advances the predecessor boundary,
  // so A's receipt is spent: a tick-3 candidate stays Ended
  // until B's own 503 confirms B's stop, with or without A's
  // repeat.
  for (const repeat of [false, true]) {
    let worldCalls = 0, statusCalls = 0, captureCalls = 0;
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => tick === undefined ? {} : ({state: 'stopped', snapshot_tick: tick})});
    const termination = {termination_schema: 1, kind: 'opg_paired_trial_termination',
      stage: 'started', last_tick: 4, trace_sha256: 'a'.repeat(64), reason: 'graceful_stop'};
    const {ctx, roomElements, tick, slots, capture} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        if (statusCalls === 2) return stopAt(10);
        return {ok: true, status: 200, json: async () => ({termination})};
      }
      if (path === '/capture-status') {
        captureCalls++;
        if (captureCalls === 1) return {ok: true, status: 200,
          json: async () => ({schema: 1, snapshot_tick: 10, eligible_tick: null, reason: 'awaiting_pair'})};
        if (repeat && captureCalls === 2) return stopAt(); // A's repeat tickless 503
        return stopAt(4); // B's own 503
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      return {ok: true, status: 200, json: async () => worldAt([10, 3, 3][worldCalls - 1])};
    });
    await sleep(0);
    await slots(); // A confirms its stop at tick 10
    assert.equal(roomElements.status.textContent, stopped, `repeat ${repeat}`);
    if (repeat) await capture(); // A's repeat tickless 503 completes
    await slots(); // B's termination-only stop at tick 4, before any B snapshot
    assert.match(roomElements.status.textContent, /^Ended/, `repeat ${repeat}`);
    assert.ok(rolesDisabled(roomElements), `repeat ${repeat}`);
    assert.equal(vm.runInContext('endedLastTick', ctx), 4, `repeat ${repeat}`);
    await tick(); // tick-3 candidate: A's receipt cannot confirm B's stop
    assert.match(roomElements.status.textContent, /^Ended/, `repeat ${repeat}`);
    assert.ok(rolesDisabled(roomElements), `repeat ${repeat}`);
    await capture(); // B's own 503 at tick 4
    assert.match(roomElements.status.textContent, /^Ended/, `repeat ${repeat}`);
    assert.ok(rolesDisabled(roomElements), `repeat ${repeat}`);
    await tick(); // snapshot after B's own confirmation recovers
    assert.match(roomElements.status.textContent, /^Live/, `repeat ${repeat}`);
    assert.equal(roomElements.tick.textContent, 'Map tick: 3', `repeat ${repeat}`);
    assert.ok(rolesEnabled(roomElements), `repeat ${repeat}`);
  }

  // A current-room stop poll issued before the loss latch defers
  // recovery: B recovers and settles at tick 2, its capture-status
  // poll is left pending, and a status fetch reset latches Ended.
  // The pending poll belongs to B's generation whenever it was
  // issued, so a tick-0 snapshot delivered before the poll's 503
  // headers — or after them, or after the full 503 — stays Ended
  // at every mid-sequence step; the next snapshot after the 503
  // recovers.
  for (const order of ['snapshot-first', 'headers-first', 'stop-first']) {
    let worldCalls = 0, statusCalls = 0, captureCalls = 0;
    let resolveHeaders, resolveBody, resolveWorld;
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => ({state: 'stopped', snapshot_tick: tick})});
    const {roomElements, tick, slots, capture} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        if (statusCalls === 2) return stopAt(10);
        throw new TypeError('fetch reset');
      }
      if (path === '/capture-status') {
        captureCalls++;
        if (captureCalls === 1) return {ok: true, status: 200,
          json: async () => ({schema: 1, snapshot_tick: 10, eligible_tick: null, reason: 'awaiting_pair'})};
        return new Promise(resolve => {
          resolveHeaders = () => resolve({ok: false, status: 503,
            json: () => new Promise(bodyResolve => {
              resolveBody = () => bodyResolve({state: 'stopped', snapshot_tick: 2});
            })});
        });
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      if (worldCalls === 4) return new Promise(resolve => {
        resolveWorld = () => resolve({ok: true, status: 200, json: async () => worldAt(0)});
      });
      return {ok: true, status: 200, json: async () => worldAt([10, 2, 2, 0, 0][worldCalls - 1])};
    });
    await sleep(0);
    await slots(); // A ends at tick 10
    await tick(); // B provisionally recovers at tick 2
    assert.match(roomElements.status.textContent, /^Live/, order);
    await tick(); // B settles at tick 2
    assert.match(roomElements.status.textContent, /^Live/, order);
    const pendingStop = capture(); // B's stop poll issued before the latch
    await slots(); // status fetch reset latches B Ended
    assert.equal(roomElements.status.textContent, stopped, order);
    assert.ok(rolesDisabled(roomElements), order);
    const pendingWorld = tick(); // tick-0 snapshot requested
    if (order === 'snapshot-first') {
      resolveWorld(); await pendingWorld;
      // Mid-sequence: the pre-latch poll is still outstanding, so
      // the snapshot must not enable roles.
      assert.equal(roomElements.status.textContent, stopped, order);
      assert.ok(rolesDisabled(roomElements), order);
      resolveHeaders(); await sleep(0); // B's 503 headers arrive
      assert.equal(roomElements.status.textContent, stopped, order);
      assert.ok(rolesDisabled(roomElements), order);
    } else if (order === 'headers-first') {
      resolveHeaders(); await sleep(0); // B's 503 headers arrive first
      assert.equal(roomElements.status.textContent, stopped, order);
      resolveWorld(); await pendingWorld;
      assert.equal(roomElements.status.textContent, stopped, order);
      assert.ok(rolesDisabled(roomElements), order);
    } else {
      resolveHeaders(); await sleep(0);
      resolveBody(); await pendingStop; // full 503 settles first
      assert.equal(roomElements.status.textContent, stopped, order);
      resolveWorld(); await pendingWorld;
      // The snapshot was requested before B's confirmation
      // receipt, so it stays Ended.
      assert.equal(roomElements.status.textContent, stopped, order);
      assert.ok(rolesDisabled(roomElements), order);
    }
    if (order !== 'stop-first') {
      resolveBody(); await pendingStop; // B's 503 body reports tick 2
      assert.equal(roomElements.status.textContent, stopped, order);
      assert.ok(rolesDisabled(roomElements), order);
    }
    await tick(); // snapshot requested after B's 503 recovers
    assert.equal(roomElements.status.textContent, 'Waiting · Watching the room at tick 0.', order);
    assert.ok(rolesEnabled(roomElements), order);
  }

  // A continuation snapshot applies the outstanding-poll check:
  // B provisionally recovers at tick 2, a fetch reset latches it
  // Ended, the tick-3 snapshot is requested, and then B's stop
  // poll is issued. Delivering tick 3 before the poll's tick-3
  // 503 holds Ended with roles disabled; with the headers first
  // the page also stays Ended, and after the 503 fully settles a
  // post-confirmation tick-0 snapshot recovers in every order. A
  // benign poll settling applies the held continuation at once,
  // while a poll loss after the snapshot's body leaves the latch
  // for the next snapshot.
  for (const order of ['snapshot-first', 'headers-first', 'stop-first', 'benign-poll', 'poll-loss']) {
    let worldCalls = 0, statusCalls = 0, captureCalls = 0;
    let resolveHeaders, resolveBody, resolveWorld, rejectPoll;
    const stopAt = tick => ({ok: false, status: 503,
      json: async () => ({state: 'stopped', snapshot_tick: tick})});
    const {ctx, roomElements, tick, slots, capture} = makeRoom(async path => {
      if (path === '/status') {
        statusCalls++;
        if (statusCalls === 1) return {ok: true, status: 200, json: async () => ({state: 'running', slots: {car: {state: 'unclaimed'}, walker: {state: 'unclaimed'}}})};
        if (statusCalls === 2) return stopAt(10);
        throw new TypeError('fetch reset');
      }
      if (path === '/capture-status') {
        captureCalls++;
        if (captureCalls === 1) return {ok: true, status: 200,
          json: async () => ({schema: 1, snapshot_tick: 10, eligible_tick: null, reason: 'awaiting_pair'})};
        if (order === 'benign-poll') return new Promise(resolve => {
          resolveHeaders = () => resolve({ok: true, status: 200,
            json: async () => ({schema: 1, snapshot_tick: 3, eligible_tick: null, reason: 'awaiting_pair'})});
        });
        if (order === 'poll-loss') return new Promise((resolve, reject) => {
          rejectPoll = () => reject(new TypeError('fetch reset'));
        });
        return new Promise(resolve => {
          resolveHeaders = () => resolve({ok: false, status: 503,
            json: () => new Promise(bodyResolve => {
              resolveBody = () => bodyResolve({state: 'stopped', snapshot_tick: 3});
            })});
        });
      }
      if (path !== '/world') return {ok: true, status: 200, json: async () => ({})};
      worldCalls++;
      if (worldCalls === 3) return new Promise(resolve => {
        resolveWorld = () => resolve({ok: true, status: 200, json: async () => worldAt(3)});
      });
      return {ok: true, status: 200, json: async () => worldAt((order === 'poll-loss' ? [10, 2, 3, 3] : [10, 2, 3, 0])[worldCalls - 1])};
    });
    await sleep(0);
    await slots(); // A ends at tick 10
    await tick(); // B provisionally recovers at tick 2
    assert.match(roomElements.status.textContent, /^Live/, order);
    await slots(); // fetch reset latches B Ended before it settles
    assert.equal(roomElements.status.textContent, stopped, order);
    const pendingWorld = tick(); // tick-3 continuation snapshot requested
    const pendingStop = capture(); // B's stop poll issued second
    if (order === 'snapshot-first' || order === 'benign-poll' || order === 'poll-loss') {
      resolveWorld(); await pendingWorld;
      // Mid-sequence: the continuation snapshot is held while
      // B's poll is outstanding.
      assert.equal(roomElements.status.textContent, stopped, order);
      assert.ok(rolesDisabled(roomElements), order);
    }
    if (order === 'snapshot-first') {
      resolveHeaders(); await sleep(0); // B's 503 headers arrive
      assert.equal(roomElements.status.textContent, stopped, order);
      assert.ok(rolesDisabled(roomElements), order);
      resolveBody(); await pendingStop; // B's 503 body reports tick 3
    } else if (order === 'headers-first') {
      resolveHeaders(); await sleep(0); // B's 503 headers arrive first
      assert.equal(roomElements.status.textContent, stopped, order);
      resolveWorld(); await pendingWorld;
      assert.equal(roomElements.status.textContent, stopped, order);
      assert.ok(rolesDisabled(roomElements), order);
      resolveBody(); await pendingStop;
    } else if (order === 'stop-first') {
      resolveHeaders(); await sleep(0);
      resolveBody(); await pendingStop; // full 503 settles first
      assert.equal(roomElements.status.textContent, stopped, order);
      resolveWorld(); await pendingWorld;
      assert.equal(roomElements.status.textContent, stopped, order);
      assert.ok(rolesDisabled(roomElements), order);
    } else if (order === 'benign-poll') {
      resolveHeaders(); await pendingStop; // benign 200 settles the blocker
      // The held continuation applies on settle, map included.
      assert.match(roomElements.status.textContent, /^Live/, order);
      assert.equal(roomElements.tick.textContent, 'Map tick: 3', order);
      assert.ok(rolesEnabled(roomElements), order);
      continue;
    } else { // poll-loss
      rejectPoll(); await pendingStop; // loss after the snapshot's body
      assert.equal(roomElements.status.textContent, stopped, order);
      assert.ok(rolesDisabled(roomElements), order);
      await tick(); // next tick-3 snapshot recovers as continuation
      assert.match(roomElements.status.textContent, /^Live/, order);
      assert.equal(roomElements.tick.textContent, 'Map tick: 3', order);
      assert.ok(rolesEnabled(roomElements), order);
      continue;
    }
    assert.equal(roomElements.status.textContent, stopped, order);
    assert.ok(rolesDisabled(roomElements), order);
    assert.equal(vm.runInContext('endedLastTick', ctx), 3, order);
    await tick(); // post-confirmation tick-0 snapshot recovers
    assert.equal(roomElements.status.textContent, 'Waiting · Watching the room at tick 0.', order);
    assert.ok(rolesEnabled(roomElements), order);
  }

  // Sol r13 regressions, driven through the page's own request()
  // with held probe polls so issue order and delivery order are
  // controlled independently.
  const probeRoom = async () => {
    const pending = new Map(), worlds = [];
    const ok = body => ({status: 200, ok: true, json: async () => body});
    const room = makeRoom(path => {
      if (path === '/world' && !worlds.armed) return ok(worldAt(10));
      if (path === '/world') return new Promise((resolve, reject) => worlds.push({resolve, reject}));
      if (!path.startsWith('/probe-')) return ok({});
      return new Promise((resolve, reject) => pending.set(path, {resolve, reject}));
    });
    await sleep(0); // initial tick-10 snapshot settles
    worlds.armed = true;
    const issue = name => {
      const path = '/probe-' + name;
      room.ctx.probePath = path;
      const promise = vm.runInContext('request(probePath).catch(()=>{})', room.ctx);
      const wait = pending.get(path);
      return {answer: resp => {wait.resolve(resp); return promise;},
        lose: async () => {wait.reject(new TypeError('probe loss')); await promise;
          // Every room's loss-confirmation record is keyed by that
          // room's own identity — never `undefined`, which would
          // merge distinct rooms' loss state into one record.
          assert.equal(vm.runInContext(
            'episode ? [...episode.lossByRoom.keys()].includes(undefined) : false',
            room.ctx), false, 'lossByRoom keyed by undefined');}};
    };
    const world = () => {
      const promise = vm.runInContext("request('/world').catch(()=>{})", room.ctx);
      const wait = worlds.at(-1);
      return {answer: tick => {wait.resolve(ok(worldAt(tick))); return promise;},
        answerBody: body => {wait.resolve(ok(body)); return promise;}};
    };
    return {...room, issue, world};
  };
  const s503 = tick => ({status: 503, ok: false,
    json: async () => tick === undefined ? {} : {snapshot_tick: tick}});
  const term = tick => ({status: 200, ok: true, json: async () => ({termination: {
    termination_schema: 1, kind: 'opg_paired_trial_termination', last_tick: tick,
    stage: 'started', trace_sha256: 'a'.repeat(64), reason: 'graceful_stop'}})});

  // Defect 1: an old poll must not enable roles while the active
  // room's stop poll is pending. A's poll is issued after B's
  // tick-2 snapshot request and held across B's recovery; B's
  // connection loss latches Ended; B's tick-3 continuation is
  // held while B's poll is pending. A's delayed tick-10 503
  // then enters the chain as B's corrected final tick, but the
  // recovery it would grant stays deferred — Ended with roles
  // disabled — until B's poll settles: a tick-3 503 keeps Ended
  // (and a post-confirmation tick-0 snapshot recovers), while a
  // benign settle applies the held recovery at once.
  for (const settle of ['stop', 'benign']) {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const b = r.world(), old = r.issue('A-old');
    await b.answer(2); // B provisionally recovers at tick 2
    assert.match(r.roomElements.status.textContent, /^Live/, settle);
    assert.ok(rolesEnabled(r.roomElements), settle);
    await r.issue('B-loss').lose(); // B connection loss latches Ended
    assert.equal(r.roomElements.status.textContent, stopped, settle);
    assert.ok(rolesDisabled(r.roomElements), settle);
    const b3 = r.world(), keep = r.issue('B-poll');
    await b3.answer(3); // tick-3 continuation held while B's poll is pending
    assert.equal(r.roomElements.status.textContent, stopped, settle);
    assert.ok(rolesDisabled(r.roomElements), settle);
    await old.answer(s503(10)); // A's delayed 503 must not enable roles
    assert.equal(r.roomElements.status.textContent, stopped, settle);
    assert.ok(rolesDisabled(r.roomElements), settle);
    if (settle === 'stop') {
      await keep.answer(s503(3)); // B's pending poll reports B stopped at 3
      assert.equal(r.roomElements.status.textContent, stopped, settle);
      assert.ok(rolesDisabled(r.roomElements), settle);
      assert.equal(vm.runInContext('endedLastTick', r.ctx), 3, settle);
      await r.world().answer(0); // post-confirmation snapshot recovers
      assert.equal(r.roomElements.status.textContent,
        'Waiting · Watching the room at tick 0.', settle);
      assert.ok(rolesEnabled(r.roomElements), settle);
    } else {
      await keep.answer({status: 200, ok: true, json: async () => ({})});
      // Benign settle: the held recovery applies at once.
      assert.match(r.roomElements.status.textContent, /^Live/, settle);
      assert.equal(r.roomElements.tick.textContent, 'Map tick: 3', settle);
      assert.ok(rolesEnabled(r.roomElements), settle);
    }
  }

  // Defect 3: a same-tick repeat must not erase an earlier
  // confirmation. B's tick-4 503 confirms B; a termination-only
  // repeat at tick 4 follows. A tick-5 snapshot holds Ended (at
  // or beyond the reference), and the tick-3 snapshot then
  // recovers on B's preserved confirmation.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('B-stop').answer(s503(4));
    await r.issue('B-repeat').answer(term(4));
    await r.world().answer(5);
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 4);
    await r.world().answer(3);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.equal(r.roomElements.tick.textContent, 'Map tick: 3');
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Defect 2 (minimal): an implied room's own tickless 503
  // confirms it at its implied tick. B's termination-only stop
  // at tick 4 leaves a tick-3 snapshot Ended; B's tickless 503
  // confirms B at tick 4 — the reference stays 4, never drops
  // to the candidate's tick — and the fresh tick-3 snapshot
  // recovers.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('B-implied').answer(term(4));
    await r.world().answer(3);
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 4);
    await r.issue('B-confirm').answer(s503()); // B's own tickless 503
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 4);
    await r.world().answer(3); // snapshot after B's confirmation recovers
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.equal(r.roomElements.tick.textContent, 'Map tick: 3');
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Defect 2 (120-order sweep): two implied stops (termination
  // evidence at ticks 7 and 4) and two older tickless receipts
  // are issued before the tick-3 candidate; all 120 delivery
  // orders hold Ended with roles disabled at every step. C's
  // own 503 then confirms C at tick 4 — tickless or reporting
  // tick 4 — the reference stays 4, and the fresh tick-3
  // snapshot recovers in every order.
  {
    const permutations = items => items.length
      ? items.flatMap((x, i) => permutations(items.filter((_, j) => i !== j)).map(p => x + p))
      : [''];
    assert.equal(permutations(['A', 'B', 'C', 'D', 'S']).length, 120);
    // Rooms are independent, so the 240 orders run through a
    // small worker pool: sequential macrotask sleeps otherwise
    // push the harness past its subprocess timeout under load.
    const sweepJobs = [];
    for (const matchingTick of [undefined, 4]) {
      for (const delivery of permutations(['A', 'B', 'C', 'D', 'S'])) {
        sweepJobs.push(async () => {
        const r = await probeRoom();
        await r.issue('base-end').answer(s503(10));
        const older = r.issue('old-A'), impB = r.issue('B-implied'),
          mid = r.issue('old-B'), impC = r.issue('C-implied'), candidate = r.world();
        const todo = {A: () => older.answer(s503()), B: () => impB.answer(term(7)),
          C: () => mid.answer(s503()), D: () => impC.answer(term(4)),
          S: () => candidate.answer(3)};
        const label = `${delivery} matching ${matchingTick}`;
        for (const key of delivery) {
          await todo[key]();
          assert.match(r.roomElements.status.textContent, /^Ended/, `${label} after ${key}`);
          assert.ok(rolesDisabled(r.roomElements), `${label} after ${key}`);
        }
        assert.equal(vm.runInContext('endedLastTick', r.ctx), 4, label);
        await r.issue('C-confirm').answer(s503(matchingTick));
        assert.match(r.roomElements.status.textContent, /^Ended/, label);
        assert.ok(rolesDisabled(r.roomElements), label);
        assert.equal(vm.runInContext('endedLastTick', r.ctx), 4, label);
        await r.world().answer(3);
        assert.match(r.roomElements.status.textContent, /^Live/, label);
        assert.equal(r.roomElements.tick.textContent, 'Map tick: 3', label);
        assert.ok(rolesEnabled(r.roomElements), label);
        });
      }
    }
    let sweepNext = 0;
    await Promise.all(Array.from({length: 12}, async () => {
      while (sweepNext < sweepJobs.length) await sweepJobs[sweepNext++]();
    }));
  }

  // Sol r14 defect 1: a tickless 503 must bind to the earliest
  // unconfirmed predecessor before candidate stop selection can
  // consume it. Termination-only stops at ticks 7, 5, and 4 imply
  // successive rooms; E's tick-3 snapshot is buffered; a tickless
  // 503 is then requested, and E's termination-only stop at
  // tick 3 after it. In either delivery order the tickless 503
  // confirms the implied tick-4 predecessor, E's stop stays
  // unconfirmed, and a fresh tick-0 snapshot stays Ended with
  // roles disabled — selecting E's ticked stop first must not
  // let confirmFor reassign the 503 to E. E's own tick-3 503
  // then confirms E, and the next tick-0 snapshot recovers.
  for (const order of ['503-first', 'term-first']) {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('implied-7').answer(term(7));
    await r.issue('implied-5').answer(term(5));
    await r.issue('implied-4').answer(term(4));
    await r.world().answer(3); // E buffered below the tick-4 reference
    assert.match(r.roomElements.status.textContent, /^Ended/, order);
    assert.ok(rolesDisabled(r.roomElements), order);
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 4, order);
    const tickless = r.issue('tickless-503'), eTerm = r.issue('E-term');
    const deliveries = order === '503-first'
      ? [() => tickless.answer(s503()), () => eTerm.answer(term(3))]
      : [() => eTerm.answer(term(3)), () => tickless.answer(s503())];
    for (const deliver of deliveries) {
      await deliver();
      assert.match(r.roomElements.status.textContent, /^Ended/, order);
      assert.ok(rolesDisabled(r.roomElements), order);
    }
    await r.world().answer(0); // fresh snapshot: E still unconfirmed
    assert.match(r.roomElements.status.textContent, /^Ended/, order);
    assert.ok(rolesDisabled(r.roomElements), order);
    await r.issue('E-confirm').answer(s503(3)); // E's own 503 confirms E
    assert.match(r.roomElements.status.textContent, /^Ended/, order);
    assert.ok(rolesDisabled(r.roomElements), order);
    await r.world().answer(0); // snapshot after E's confirmation recovers
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.', order);
    assert.ok(rolesEnabled(r.roomElements), order);
  }

  // Sol r14 defect 2: a connection loss binds to its own room.
  // B recovers at tick 8 and its poll fails with a connection
  // loss; termination-only stops at ticks 7, 5, and 4 then imply
  // successive later rooms. A tick-3 snapshot must stay Ended at
  // reference 4 with roles disabled — B's loss confirms B only,
  // never the tick-4 room — until the tick-4 room's own 503
  // confirms it, after which a fresh tick-3 snapshot recovers.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(8); // B recovers at tick 8
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    await r.issue('B-loss').lose(); // B's poll fails: loss latches Ended
    assert.equal(r.roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('implied-7').answer(term(7));
    await r.issue('implied-5').answer(term(5));
    await r.issue('implied-4').answer(term(4));
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(3); // B's loss must not authorize this recovery
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 4);
    await r.issue('C-confirm').answer(s503(4)); // tick-4 room's own 503
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(3); // snapshot after that confirmation recovers
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.equal(r.roomElements.tick.textContent, 'Map tick: 3');
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r15 defect 1a: a second stop report must not erase the
  // same room's loss confirmation. B recovers at tick 2 and its
  // poll fails; B then also reports a corrected final tick of 5
  // through a termination-only response. The correction is B's
  // own stop report, so B's loss still confirms B: C's tick-0
  // snapshot recovers instead of staying Ended at reference 5.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(2); // B recovers at tick 2
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    await r.issue('B-loss').lose(); // B's poll fails: loss latches Ended
    assert.equal(r.roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('B-corrected').answer(term(5)); // B's corrected final tick
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 5);
    await r.world().answer(0); // C recovers on B's loss confirmation
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r15 defect 1b: the same erasure through replay order.
  // B's tick-2 termination request is issued before B's failed
  // poll but delivered after it, so replay ends B through the
  // termination and consumes B's loss stop as a same-tick
  // report. B's loss still confirms B, and C's tick-0 snapshot
  // recovers at reference 2.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(2); // B recovers at tick 2
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    const bTerm = r.issue('B-term'); // issued before the failed poll, held
    await r.issue('B-loss').lose(); // B's poll fails, delivered first
    assert.equal(r.roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(r.roomElements));
    await bTerm.answer(term(2)); // B's termination delivered after the loss
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 2);
    await r.world().answer(0); // C recovers on B's loss confirmation
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r15 defect 2: an old loss must not enable roles after
  // the next room ends. B recovers at tick 2 and loses its
  // connection; C recovers at tick 0 on B's loss alone, then
  // ends with a tick-1 termination-only response and no
  // confirmation of its own. The next tick-2 snapshot must stay
  // Ended with roles disabled — B's continuation state belongs
  // to B and cannot resurrect C's room — until C's own 503
  // confirms C and a fresh tick-0 snapshot recovers.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(2); // B recovers at tick 2
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    await r.issue('B-loss').lose(); // B's poll fails: loss latches Ended
    assert.equal(r.roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // C recovers on B's loss alone
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(r.roomElements));
    await r.issue('C-term').answer(term(1)); // C ends, unconfirmed
    assert.equal(r.roomElements.status.textContent,
      'Ended · Room stopped cleanly.');
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 1);
    await r.world().answer(2); // B's continuation must not enable roles
    assert.equal(r.roomElements.status.textContent,
      'Ended · Room stopped cleanly.');
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('C-confirm').answer(s503(1)); // C's own 503 confirms C
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // snapshot after C's confirmation recovers
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r16 defect 1 (immediate): a termination report voids
  // same-room continuation whatever the incoming tick. B
  // recovers at tick 2 and settles at tick 3; B's termination
  // poll is issued, then B's second poll fails. The termination
  // (final tick 5) is delivered before the next snapshot: the
  // tick-6 snapshot stays Ended at reference 5 with roles
  // disabled instead of continuing B past its termination, and
  // only B's own 503 plus a tick-0 restart recovers.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(2); // B recovers at tick 2
    await r.world().answer(3); // B settles at tick 3
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    const bTerm = r.issue('B-term'); // termination poll issued, held
    await r.issue('B-loss').lose(); // B's second poll fails: loss latches
    assert.equal(r.roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(r.roomElements));
    await bTerm.answer(term(5)); // B's termination: final tick 5
    assert.equal(r.roomElements.status.textContent,
      'Ended · Room stopped cleanly.');
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 5);
    await r.world().answer(6); // continuation must not bypass the termination
    assert.equal(r.roomElements.status.textContent,
      'Ended · Room stopped cleanly.');
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 5);
    await r.issue('B-confirm').answer(s503(5)); // B's own 503 confirms B
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // tick restart after confirmation recovers
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r16 defect 1 (held): the same bypass through the held
  // continuation path. The tick-6 snapshot is held while a
  // benign B poll is outstanding; B's termination then arrives,
  // and the benign settle must not apply the held continuation.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(2); // B recovers at tick 2
    await r.world().answer(3); // B settles at tick 3
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    const bTerm = r.issue('B-term'); // termination poll issued, held
    await r.issue('B-loss').lose(); // B's second poll fails: loss latches
    assert.equal(r.roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(r.roomElements));
    const benign = r.issue('B-benign'); // benign poll outstanding
    await r.world().answer(6); // continuation snapshot held by the poll
    assert.equal(r.roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(r.roomElements));
    await bTerm.answer(term(5)); // termination arrives while held
    assert.equal(r.roomElements.status.textContent,
      'Ended · Room stopped cleanly.');
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 5);
    await benign.answer({status: 200, ok: true, json: async () => ({})});
    // Benign settle: the voided continuation must not apply.
    assert.equal(r.roomElements.status.textContent,
      'Ended · Room stopped cleanly.');
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 5);
    await r.issue('B-confirm').answer(s503(5)); // B's own 503 confirms B
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // tick restart after confirmation recovers
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r16 defect 1 (provisional): the termination is a
  // post-latch stop report while B is only provisionally
  // recovered. The tick-6 snapshot is judged as a candidate and
  // stays Ended at reference 5.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(2); // B provisionally recovers at tick 2
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    const bTerm = r.issue('B-term'); // termination poll issued, held
    await r.issue('B-loss').lose(); // B's poll fails: loss latches Ended
    assert.equal(r.roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(r.roomElements));
    await bTerm.answer(term(5)); // B's termination delivered after the loss
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(6); // continuation must not bypass the termination
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 5);
    await r.issue('B-confirm').answer(s503(5)); // B's own 503 confirms B
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // tick restart after confirmation recovers
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r16 defect 1 (tick below the loss): a termination whose
  // final tick is below the failed poll's tick is still B's own
  // stop report and still voids continuation.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(2); // B recovers at tick 2
    await r.world().answer(2); // B settles at tick 2
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    const bTerm = r.issue('B-term'); // termination poll issued, held
    await r.issue('B-loss').lose(); // B's tick-2 poll fails: loss latches
    assert.equal(r.roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(r.roomElements));
    await bTerm.answer(term(1)); // termination final tick below the loss
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 2);
    await r.world().answer(6); // continuation is void: stays Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('B-confirm').answer(s503(2)); // B's own 503 confirms B
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // tick restart after confirmation recovers
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r16 defect 2: replay must not move B's loss report past
  // an implied room. B recovers at tick 2; a tick-2 termination
  // poll and a tick-1 termination poll are issued, then B's
  // loss poll fails first. The tick-2 report ends B and the
  // tick-1 report implies a later room: both tick-0 snapshots
  // stay Ended with roles disabled — B's loss confirms B only,
  // never the tick-1 room — until that room's own 503 confirms
  // it and a fresh tick-0 snapshot recovers.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(2); // B recovers at tick 2
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    const bTerm = r.issue('B-term'); // will report B's final tick 2
    const implied = r.issue('implied-1'); // will report a later room at 1
    await r.issue('B-loss').lose(); // B's loss poll fails first
    assert.equal(r.roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(r.roomElements));
    await bTerm.answer(term(2)); // B's termination ends B
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await implied.answer(term(1)); // later implied room ends at tick 1
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // B's loss must not authorize this recovery
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 1);
    await r.world().answer(0); // replay must not move the loss report
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('C-confirm').answer(s503(1)); // tick-1 room's own 503
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // snapshot after that confirmation recovers
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r17 defect 1 (corrected-final variant): B's loss poll
  // is issued after the first tick-0 snapshot request, so the
  // tick-1 report ends that candidate in stop selection and
  // B's loss stop is still unused when the second tick-0
  // snapshot replays. The loss stop must not join the tick-1
  // room's stop set as a corrected final tick: both snapshots
  // stay Ended until the tick-1 room's own 503 confirms it.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(2); // B recovers at tick 2
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    const bTerm = r.issue('B-term'); // will report B's final tick 2
    const c1 = r.world(); // first tick-0 snapshot request, held
    const implied = r.issue('implied-1'); // will report a later room at 1
    await r.issue('B-loss').lose(); // B's loss poll fails first
    assert.equal(r.roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(r.roomElements));
    await bTerm.answer(term(2)); // B's termination ends B
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await implied.answer(term(1)); // later room ends at tick 1
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await c1.answer(0); // first tick-0 snapshot stays Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // replay must not move the loss report
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('C-confirm').answer(s503(1)); // tick-1 room's own 503
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // snapshot after that confirmation recovers
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r17 defect 1 (implied-advance variant): a tick-3
  // snapshot at or above the tick-1 reference advances the
  // chain through implied stops. B's loss stop must not be
  // consumed as an implied room there either: the following
  // tick-0 snapshot stays Ended until the tick-1 room's own
  // 503 confirms it.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(2); // B recovers at tick 2
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    const bTerm = r.issue('B-term'); // will report B's final tick 2
    const implied = r.issue('implied-1'); // will report a later room at 1
    await r.issue('B-loss').lose(); // B's loss poll fails first
    assert.equal(r.roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(r.roomElements));
    await bTerm.answer(term(2)); // B's termination ends B
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await implied.answer(term(1)); // later implied room ends at tick 1
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(3); // implied advance must not spend B's loss
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // B's loss must not authorize this recovery
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('C-confirm').answer(s503(1)); // tick-1 room's own 503
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // snapshot after that confirmation recovers
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r16 defect 1 (old-generation termination): a
  // termination record delivered by a poll issued before B
  // recovered still ends B in the chain, so it also voids
  // B's continuation: the tick-6 snapshot stays Ended at
  // reference 5 instead of resurrecting B.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const b = r.world(), old = r.issue('A-old'); // old-generation poll held
    await b.answer(2); // B recovers at tick 2
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    await r.issue('B-loss').lose(); // B's poll fails: loss latches Ended
    assert.equal(r.roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(r.roomElements));
    await old.answer(term(5)); // termination ends B at tick 5 in the chain
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 5);
    await r.world().answer(6); // continuation must not bypass the termination
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 5);
    await r.issue('B-confirm').answer(s503(5)); // B's own 503 confirms B
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // tick restart after confirmation recovers
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r16 defect 3: a delayed connection failure from an
  // earlier room must not latch the room now live. B's /world
  // request and an old-generation poll are both pending; B's
  // tick-2 snapshot recovers Live, and rejecting the old poll
  // leaves B Live with roles enabled. A failure of B's own
  // generation still latches, and pure-loss continuation still
  // recovers the same room.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const b = r.world(), old = r.issue('A-old');
    await b.answer(2); // B recovers at tick 2
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    await old.lose(); // delayed A-generation failure: B stays Live
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.equal(r.roomElements.tick.textContent, 'Map tick: 2');
    assert.ok(rolesEnabled(r.roomElements));
    await r.issue('B-loss').lose(); // B's own failure still latches Ended
    assert.equal(r.roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(3); // pure-loss continuation recovers B
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r17 defect 1 (exact sequence): B's termination poll,
  // C's tick-1 snapshot, C's termination poll, and B's failing
  // poll are issued in that order; the loss is delivered
  // first, then both terminations, then C's snapshot. Replay
  // must not attach B's loss to C's stop set: the next tick-0
  // snapshot stays Ended until C's own 503 confirms C.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(2); // B recovers at tick 2
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    const bTerm = r.issue('B-term');
    const cSnap = r.world(); // C's tick-1 snapshot request, held
    const cTerm = r.issue('C-term');
    await r.issue('B-loss').lose(); // B's loss delivered first
    assert.equal(r.roomElements.status.textContent, stopped);
    assert.ok(rolesDisabled(r.roomElements));
    await bTerm.answer(term(2)); // B's termination ends B
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await cTerm.answer(term(1)); // C's termination ends C at tick 1
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await cSnap.answer(1); // C's snapshot: Ended at reference 1
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // B's loss must not confirm C
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('C-confirm').answer(s503(1)); // C's own 503
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // snapshot after C's confirmation recovers
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r17 defect 2: a second B poll issued before the
  // termination polls is held; B ends at tick 2, an implied
  // room ends at tick 1, and a tick-0 snapshot stays Ended at
  // reference 1. Rejecting the held B poll then must not
  // confirm the implied room: the loss binds to B, the room
  // live at the poll's issue, so the next tick-0 snapshot
  // stays Ended until the implied room's own 503 confirms it.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(2); // B recovers at tick 2
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    const held = r.issue('B-held'); // issued while B live, held
    const bTerm = r.issue('B-term');
    const implied = r.issue('implied-1');
    await bTerm.answer(term(2)); // B ends at tick 2
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await implied.answer(term(1)); // implied room ends at tick 1
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // Ended at reference 1
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await held.lose(); // B's delayed failure confirms B only
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // implied room still unconfirmed
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('C-confirm').answer(s503(1)); // implied room's own 503
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // snapshot after that confirmation recovers
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r17 defect 3: B settles at tick 2, its termination
  // poll is issued, a later B poll fails and latches Ended,
  // and B's termination record is then delivered. C recovers
  // at tick 1 and its own poll fails before C settles: C's
  // tick-3 snapshot recovers as C's pure-loss continuation,
  // because B's termination record is keyed to B and voids
  // nothing for C. The benign-poll control recovers the same
  // way.
  for (const settle of ['termination', 'benign']) {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(2); // B recovers at tick 2
    await r.world().answer(2); // B settles at tick 2
    assert.match(r.roomElements.status.textContent, /^Live/, settle);
    assert.ok(rolesEnabled(r.roomElements), settle);
    const bTerm = r.issue('B-term'); // B's termination poll, held
    await r.issue('B-loss').lose(); // B's later poll fails: latch
    assert.equal(r.roomElements.status.textContent, stopped, settle);
    assert.ok(rolesDisabled(r.roomElements), settle);
    if (settle === 'termination') await bTerm.answer(term(2));
    else await bTerm.answer({status: 200, ok: true, json: async () => ({})});
    assert.match(r.roomElements.status.textContent, /^Ended/, settle);
    assert.ok(rolesDisabled(r.roomElements), settle);
    await r.world().answer(1); // C recovers at tick 1
    assert.match(r.roomElements.status.textContent, /^Live/, settle);
    assert.ok(rolesEnabled(r.roomElements), settle);
    await r.issue('C-loss').lose(); // C's own poll fails before settling
    assert.equal(r.roomElements.status.textContent, stopped, settle);
    assert.ok(rolesDisabled(r.roomElements), settle);
    await r.world().answer(3); // C's pure-loss continuation recovers
    // (status/roles only: the immediate-continuation path does
    // not draw the map frame itself; the real tick loop does)
    assert.match(r.roomElements.status.textContent, /^Live/, settle);
    assert.ok(rolesEnabled(r.roomElements), settle);
  }

  // Sol r18 defect (exact sequence): B ends at tick 2 and an
  // implied room C ends at tick 1; a tick-0 snapshot stays
  // Ended, then a poll issued while latched fails, confirming
  // C by loss. A poll held since B was live then settles: if
  // it fails, B's delayed failure must record only B's loss
  // record and never erase C's confirmation, so the next
  // tick-0 snapshot recovers exactly as in the benign control.
  for (const lateFailure of [false, true]) {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(2); // B recovers at tick 2
    assert.match(r.roomElements.status.textContent, /^Live/, String(lateFailure));
    assert.ok(rolesEnabled(r.roomElements), String(lateFailure));
    const held = r.issue('B-held'); // issued while B live, held
    const bTerm = r.issue('B-term');
    const cTerm = r.issue('C-term');
    await bTerm.answer(term(2)); // B ends at tick 2
    assert.match(r.roomElements.status.textContent, /^Ended/, String(lateFailure));
    assert.ok(rolesDisabled(r.roomElements), String(lateFailure));
    await cTerm.answer(term(1)); // implied C ends at tick 1
    assert.match(r.roomElements.status.textContent, /^Ended/, String(lateFailure));
    assert.ok(rolesDisabled(r.roomElements), String(lateFailure));
    await r.world().answer(0); // Ended at reference 1
    assert.match(r.roomElements.status.textContent, /^Ended/, String(lateFailure));
    assert.ok(rolesDisabled(r.roomElements), String(lateFailure));
    await r.issue('C-loss-latched').lose(); // C confirmed by loss
    assert.match(r.roomElements.status.textContent, /^Ended/, String(lateFailure));
    assert.ok(rolesDisabled(r.roomElements), String(lateFailure));
    if (lateFailure) await held.lose(); // B's delayed failure
    else await held.answer({status: 200, ok: true, json: async () => ({})});
    assert.match(r.roomElements.status.textContent, /^Ended/, String(lateFailure));
    assert.ok(rolesDisabled(r.roomElements), String(lateFailure));
    await r.world().answer(0); // C's loss confirmation survives
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.', String(lateFailure));
    assert.ok(rolesEnabled(r.roomElements), String(lateFailure));
  }

  // Sol r18 defect (order-swap variant): two polls held since
  // B was live fail on both sides of C's latched loss — the
  // first before it, the second after it. Neither B failure
  // may erase C's confirmation: the next tick-0 snapshot
  // recovers.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(2); // B recovers at tick 2
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    const held1 = r.issue('B-held-1'); // issued while B live, held
    const held2 = r.issue('B-held-2'); // issued while B live, held
    const bTerm = r.issue('B-term');
    const cTerm = r.issue('C-term');
    await bTerm.answer(term(2)); // B ends at tick 2
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await cTerm.answer(term(1)); // implied C ends at tick 1
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // Ended at reference 1
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await held1.lose(); // B's first delayed failure, before C's loss
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('C-loss-latched').lose(); // C confirmed by loss
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await held2.lose(); // B's second delayed failure, after C's loss
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // C's loss confirmation survives both
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r18 defect (three-room variant): B ends at tick 2,
  // implied C at tick 1, implied D at tick 0; a tick-0
  // candidate stays Ended and a latched poll failure confirms
  // D by loss. Two delayed failures then land after D's
  // confirmation: a poll issued while the chain ended at C
  // (binding to the chain-end room D, extending D's record)
  // and B's held poll (recording only B). Neither may erase
  // D's confirmation: the next tick-0 snapshot recovers.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(2); // B recovers at tick 2
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    const heldB = r.issue('B-held'); // issued while B live, held
    const bTerm = r.issue('B-term');
    const cTerm = r.issue('C-term');
    await bTerm.answer(term(2)); // B ends at tick 2
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await cTerm.answer(term(1)); // implied C ends at tick 1
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // Ended at reference 1
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    const cEra = r.issue('C-era-latched'); // issued at C chain-end, held
    await r.issue('D-term').answer(term(0)); // implied D ends at tick 0
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // candidate: D unconfirmed
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('D-loss-latched').lose(); // D confirmed by loss
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await cEra.lose(); // C-era failure binds chain-end D
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await heldB.lose(); // B's delayed failure records only B
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(0); // D's loss confirmation survives both
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r19 regression helpers: read the per-room loss records
  // and stop sequences back out of the page.
  const lossRecords = r => {
    const records = JSON.parse(vm.runInContext(
      'JSON.stringify([...episode.lossByRoom].map(([k, v]) => ' +
      '({key: k, stopSet: [...v.stopSet], bodyCounter: v.bodyCounter, ' +
      'contradictedSeq: v.contradictedSeq ?? null})))', r.ctx));
    // Room-identity exclusivity (Sol r21 typed tokens, r22
    // identity resolution): distinct rooms' typed stop sets
    // are disjoint, and each loss record confirms at most one
    // visible room identity. A record matches an identity by
    // its own key, or by unambiguous intersection (it
    // intersects that room's set, no other visible room's
    // set, and its key is no other visible room's identity —
    // the boundary-migration case). A record captured before
    // replay split its room may still intersect both rooms'
    // sets; identity resolution assigns it to its own room
    // only. The visible room identities are the chain-end
    // room (RKey/RStopSet; a live candidate's predecessor
    // set is that same room) and its predecessor
    // (RPredKey/RPredStopSet). The two identities are never
    // deduped by value: identical sets under both identities
    // are exactly the collision this check exists to catch.
    const roomSets = JSON.parse(vm.runInContext(
      'JSON.stringify((() => { const o = adjudicate(episode);' +
      ' return {end: [...o.RStopSet], endKey: o.RKey,' +
      ' pred: [...(o.RPredStopSet ?? [])], predKey: o.RPredKey ?? null,' +
      ' livePred: o.live ? [...o.live.predStopSet] : null}; })())',
      r.ctx));
    const identities = [{key: roomSets.endKey, set: roomSets.end}];
    if (roomSets.pred.length)
      identities.push({key: roomSets.predKey, set: roomSets.pred});
    if (roomSets.livePred)
      assert.deepEqual([...roomSets.livePred].sort(),
        [...roomSets.end].sort(),
        'live predecessor set is not the chain-end room: ' +
        JSON.stringify(roomSets));
    for (let i = 0; i < identities.length; i++)
      for (let j = i + 1; j < identities.length; j++)
        assert.ok(!identities[i].set.some(tok =>
          identities[j].set.includes(tok)),
          'two rooms share a stop token: ' + JSON.stringify(roomSets));
    for (const rec of records) {
      const matches = identities.filter(id =>
        rec.key === id.key
        || (rec.stopSet.some(tok => id.set.includes(tok))
          && !identities.some(o => o.key === rec.key)
          && !identities.some(o => o !== id
            && rec.stopSet.some(tok => o.set.includes(tok)))));
      assert.ok(matches.length <= 1,
        'loss record confirms two rooms: ' + JSON.stringify(records) +
        ' rooms: ' + JSON.stringify(roomSets));
    }
    return records;
  };
  const stopSeqAtTick = (r, tick) => vm.runInContext(
    `episode.stops.find(s => s.tick === ${tick}).seq`, r.ctx);

  // Sol r19 defect (Sol's exact 3-step collision sequence):
  // (1) a tick-10 503, a tick-6 termination implying room X,
  // and a latched loss confirming X; (2) a tick-10 snapshot
  // body that contradicts X's loss while the page stays
  // Ended, recorded as X's contradiction sequence; (3) a
  // tick-8 termination implying a distinct room Y and its
  // latched loss. Pre-fix, both losses keyed one record under
  // `undefined`: Y's loss unioned the stop sets into {X, Y},
  // replaced X's body counter, and cleared X's contradiction
  // sequence. Post-fix each implied room keeps its own
  // record, and a tick-7 candidate then recovers past Y on
  // Y's loss.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('X-term').answer(term(6)); // implied X ends at tick 6
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 6);
    const xSeq = stopSeqAtTick(r, 6);
    await r.issue('X-loss').lose(); // X confirmed by loss
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    let records = lossRecords(r);
    assert.deepEqual(records.map(rec => rec.key), ['i:' + xSeq]);
    assert.deepEqual(records[0].stopSet, ['term:' + xSeq]);
    assert.equal(records[0].contradictedSeq, null);
    const xBodyCounter = records[0].bodyCounter;
    await r.world().answer(10); // body contradicts X's loss; still Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    records = lossRecords(r);
    assert.equal(records.length, 1);
    const xContradicted = records[0].contradictedSeq;
    assert.equal(xContradicted, vm.runInContext('lastSnapshotSeq', r.ctx));
    await r.issue('Y-term').answer(term(8)); // distinct implied Y ends at 8
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 8);
    const ySeq = stopSeqAtTick(r, 8);
    await r.issue('Y-loss').lose(); // Y confirmed by its own loss
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    records = lossRecords(r);
    assert.deepEqual(records.map(rec => rec.key).sort(),
      ['i:' + xSeq, 'i:' + ySeq].sort());
    const xRec = records.find(rec => rec.key === 'i:' + xSeq);
    const yRec = records.find(rec => rec.key === 'i:' + ySeq);
    assert.deepEqual(xRec.stopSet, ['term:' + xSeq]); // Y's loss did not union into X
    assert.deepEqual(yRec.stopSet, ['term:' + ySeq]);
    assert.equal(xRec.bodyCounter, xBodyCounter); // nor replace X's counter
    assert.equal(xRec.contradictedSeq, xContradicted); // nor clear X's sequence
    assert.equal(yRec.contradictedSeq, null);
    assert.ok(yRec.bodyCounter > xBodyCounter);
    await r.world().answer(7); // recovers past Y on Y's loss
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r19 defect (two implied rooms): a tick-10 503, a tick-1
  // termination implying room X, and a latched loss confirming
  // X; then a tick-2 termination moving the chain end to
  // implied room Y, and its latched loss. Each implied room's
  // loss record is keyed by its own stop sequence — never a
  // shared `undefined` key — so Y's loss neither unions its
  // stop set with X's nor replaces X's body counter or clears
  // X's contradiction sequence. The page stays Ended with
  // roles disabled throughout: no candidate has recovered.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('X-term').answer(term(1)); // implied X ends at tick 1
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 1);
    const xSeq = stopSeqAtTick(r, 1);
    await r.issue('X-loss').lose(); // X confirmed by loss
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    let records = lossRecords(r);
    assert.deepEqual(records.map(rec => rec.key), ['i:' + xSeq]);
    assert.deepEqual(records[0].stopSet, ['term:' + xSeq]);
    const xBodyCounter = records[0].bodyCounter;
    await r.issue('Y-term').answer(term(2)); // chain end moves to implied Y
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 2);
    const ySeq = stopSeqAtTick(r, 2);
    await r.issue('Y-loss').lose(); // Y confirmed by its own loss
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    records = lossRecords(r);
    assert.deepEqual(records.map(rec => rec.key).sort(),
      ['i:' + xSeq, 'i:' + ySeq].sort());
    const xRec = records.find(rec => rec.key === 'i:' + xSeq);
    const yRec = records.find(rec => rec.key === 'i:' + ySeq);
    assert.deepEqual(xRec.stopSet, ['term:' + xSeq]); // Y's loss did not union into X
    assert.deepEqual(yRec.stopSet, ['term:' + ySeq]);
    assert.equal(xRec.bodyCounter, xBodyCounter); // nor replace X's counter
  }

  // Sol r19 defect (per-room gating, user-visible): X's loss
  // confirms X only. A candidate whose predecessor is the
  // later implied room Y stays Ended with roles disabled on
  // X's confirmation alone, and recovers only after Y's own
  // latched loss confirms Y. Control: in a room with no Y
  // stop, the same candidate recovers on X's loss.
  {
    const control = await probeRoom();
    await control.issue('A-end').answer(s503(10));
    await control.issue('X-term').answer(term(7)); // implied X ends at 7
    await control.issue('X-loss').lose(); // X confirmed by loss
    await control.world().answer(3); // recovers past X on X's loss
    assert.match(control.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(control.roomElements));

    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(7)); // implied X ends at 7
    await r.issue('X-loss').lose(); // X confirmed by loss
    const xSeq = stopSeqAtTick(r, 7);
    const xBodyCounter = lossRecords(r)[0].bodyCounter;
    await r.issue('Y-term').answer(term(5)); // implied Y ends at 5
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    const ySeq = stopSeqAtTick(r, 5);
    await r.world().answer(3); // predecessor is Y: X's loss cannot confirm it
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('Y-loss').lose(); // Y confirmed by its own loss
    const records = lossRecords(r);
    assert.deepEqual(records.map(rec => rec.key).sort(),
      ['i:' + xSeq, 'i:' + ySeq].sort());
    assert.equal(records.find(rec => rec.key === 'i:' + xSeq).bodyCounter,
      xBodyCounter); // Y's loss left X's record untouched
    await r.world().answer(3); // recovers past Y on Y's loss
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r19 defect (three rooms): implied X (tick 7) and
  // implied Y (tick 5) are confirmed by latched losses in
  // turn while a held latched poll keeps every candidate
  // Ended; a tick-4 termination then ends the tick-3
  // candidate's room, and its latched loss confirms that
  // room. Each room keeps its own record — the implied rooms
  // keyed by their stop sequences, the candidate room by
  // its first snapshot sequence with the tick-4 stop as its
  // ending report — and no room's loss touches another's
  // record. When the held poll settles benignly the next
  // candidate recovers past the tick-4 room on its loss.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const held = r.issue('latched-held'); // outstanding latched poll
    await r.issue('X-term').answer(term(7)); // implied X ends at 7
    await r.issue('X-loss').lose(); // X confirmed by loss
    const xSeq = stopSeqAtTick(r, 7);
    await r.issue('Y-term').answer(term(5)); // implied Y ends at 5
    await r.world().answer(3); // predecessor Y, held Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    const c1Seq = vm.runInContext('episode.candidates[0].seq', r.ctx);
    await r.issue('Y-loss').lose(); // Y confirmed by its own loss
    const ySeq = stopSeqAtTick(r, 5);
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('Z-term').answer(term(4)); // tick-4 stop ends the candidate room
    await r.world().answer(3); // held Ended: that room is unconfirmed
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('Z-loss').lose(); // candidate room confirmed by loss
    const zSeq = stopSeqAtTick(r, 4);
    const records = lossRecords(r);
    assert.deepEqual(records.map(rec => rec.key).sort(),
      ['i:' + xSeq, 'i:' + ySeq, 'c:' + c1Seq].sort());
    assert.deepEqual(records.find(rec => rec.key === 'i:' + xSeq).stopSet, ['term:' + xSeq]);
    assert.deepEqual(records.find(rec => rec.key === 'i:' + ySeq).stopSet, ['term:' + ySeq]);
    assert.deepEqual(records.find(rec => rec.key === 'c:' + c1Seq).stopSet, ['term:' + zSeq]);
    await held.answer({status: 200, ok: true, json: async () => ({})});
    await r.world().answer(3); // recovers past the tick-4 room on its loss
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r20 defect: a delayed same-tick stop report moves an
  // implied room's replay boundary, splitting its loss state
  // into two records. Tick-10 503; two termination requests
  // issued (first held, second settled tick-6); a latched loss
  // confirms the implied room (boundary = second seq, record
  // keyed by it). The held first report then settles with the
  // same tick-6 termination: replay joins both reports to the
  // room (stop set [first, second]) but the boundary becomes
  // the first seq. The next latched loss must re-arm the
  // room's ONE record (resolved by stop-set intersection,
  // migrated to the new boundary key) — pre-fix it created a
  // second record and left the stale one eligible for the
  // intersection check. User-visible consequence: after a
  // snapshot body contradicts the room's loss, no stale record
  // may confirm recovery; a fresh loss re-arms and recovers.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const heldTerm = r.issue('X-term-held'); // seq 5: held
    await r.issue('X-term').answer(term(6)); // seq 6 settles: implied X at 6
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    const xSeq2 = stopSeqAtTick(r, 6);
    await r.issue('X-loss').lose(); // X confirmed by loss
    let records = lossRecords(r);
    assert.deepEqual(records.map(rec => rec.key), ['i:' + xSeq2]);
    assert.deepEqual(records[0].stopSet, ['term:' + xSeq2]);
    const firstBodyCounter = records[0].bodyCounter;
    await heldTerm.answer(term(6)); // delayed same-tick report joins X
    records = lossRecords(r);
    assert.equal(records.length, 1); // enrichment alone splits nothing
    const xSeq1 = xSeq2 - 1; // held request issued immediately before
    await r.issue('X-loss-2').lose(); // must re-arm X's one record
    records = lossRecords(r);
    assert.equal(records.length, 1);
    assert.deepEqual([...records[0].stopSet].sort(),
      ['term:' + xSeq1, 'term:' + xSeq2].sort());
    assert.ok(records[0].bodyCounter >= firstBodyCounter); // re-armed
    assert.equal(records[0].bodyCounter,
      vm.runInContext('bodyCounter', r.ctx)); // armed at the fresh loss
    assert.equal(records[0].contradictedSeq, null);
    await r.world().answer(10); // body contradicts X's loss; still Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    records = lossRecords(r);
    assert.equal(records.length, 1);
    assert.equal(records[0].contradictedSeq,
      vm.runInContext('lastSnapshotSeq', r.ctx));
    await r.issue('X-loss-3').lose(); // fresh loss re-arms the same record
    records = lossRecords(r);
    assert.equal(records.length, 1);
    assert.equal(records[0].contradictedSeq, null);
    await r.world().answer(3); // recovers past X on the re-armed loss
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r20 consequence: the split record's stale half keeps
  // its pre-enrichment body counter, so it confirms recovery
  // for a candidate whose body settled BEFORE the re-arming
  // loss — recovery with no post-loss body. Post-fix the one
  // record is armed at the fresh loss, so the held candidate
  // stays Ended until a fresh body arrives.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const heldTerm = r.issue('X-term-held');
    await r.issue('X-term').answer(term(6)); // implied X at 6
    await r.issue('X-loss').lose(); // X confirmed by loss
    const heldPoll = r.issue('latched-held'); // defers recovery
    await r.world().answer(3); // candidate body settles, recovery deferred
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await heldTerm.answer(term(6)); // enrichment moves X's boundary
    await r.issue('X-loss-2').lose(); // re-arms X's record at this loss
    await heldPoll.answer({status: 200, ok: true, json: async () => ({})});
    // No body has settled since the re-arming loss: the held
    // candidate must not recover on stale arming.
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(3); // fresh body: recovers past X
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r20 variant: three same-tick termination reports
  // arriving out of order (third, then first, then second),
  // with latched losses interleaved. The implied room keeps
  // exactly one record whose stop set accumulates all three
  // reports, re-armed by the last loss, and a candidate
  // recovers past it.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const t1 = r.issue('X-term-1');
    const t2 = r.issue('X-term-2');
    await r.issue('X-term-3').answer(term(6)); // third settles first
    await r.issue('X-loss').lose(); // X confirmed by loss
    let records = lossRecords(r);
    assert.equal(records.length, 1);
    await t1.answer(term(6)); // first report joins X (boundary moves)
    await t2.answer(term(6)); // second report joins X
    await r.issue('X-loss-2').lose(); // re-arms the one record
    records = lossRecords(r);
    assert.equal(records.length, 1);
    assert.equal(records[0].stopSet.length, 3);
    assert.equal(records[0].contradictedSeq, null);
    await r.world().answer(3); // recovers past X
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r20 key-space variant: one HTTP 200 /world body
  // carries both a tick-3 snapshot and a tick-6 termination
  // record, so the same request sequence is the candidate
  // room's first snapshot sequence AND its ending stop
  // sequence. Namespaced keys keep the candidate room's loss
  // record ('c:<seq>') distinct from any implied-room key
  // ('i:<seq>'); the room keeps one record and recovers on
  // its loss.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const mixed = r.world();
    const mixedSeq = vm.runInContext('requestSeq', r.ctx);
    await mixed.answerBody({
      tick: 3, actors: [],
      road: {crossing_x: 0, half_width: 4, crossing_half_width: 1.6},
      termination: {termination_schema: 1,
        kind: 'opg_paired_trial_termination', last_tick: 6,
        stage: 'started', trace_sha256: 'a'.repeat(64),
        reason: 'graceful_stop'}});
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('C-loss').lose(); // candidate room confirmed by loss
    const records = lossRecords(r);
    assert.equal(records.length, 1);
    assert.equal(records[0].key, 'c:' + mixedSeq);
    assert.deepEqual(records[0].stopSet, ['term:' + mixedSeq]);
    await r.world().answer(3); // recovers past the candidate room
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r21 defect: a mixed HTTP 200 body makes two rooms
  // share a loss identity. A /world response carries a
  // tick-6 snapshot and a tick-4 termination under one
  // sequence: the snapshot starts room B, the termination
  // ends the next room C after a tick-3 snapshot regresses
  // B. Pre-fix, B's synthetic stop set {seq} (its start
  // sequence, no stop evidence of its own) equalled C's
  // actual stop set {seq}, so C's latched loss record
  // matched B as well and B counted as loss-confirmed.
  // Typed tokens keep them apart: B is 'snap:<seq>', C is
  // 'term:<seq>'. The loss confirms C only, and a tick-2
  // candidate recovers past C on C's loss.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const mixed = r.world();
    const mixedSeq = vm.runInContext('requestSeq', r.ctx);
    await mixed.answerBody({
      tick: 6, actors: [],
      road: {crossing_x: 0, half_width: 4, crossing_half_width: 1.6},
      termination: {termination_schema: 1,
        kind: 'opg_paired_trial_termination', last_tick: 4,
        stage: 'started', trace_sha256: 'a'.repeat(64),
        reason: 'graceful_stop'}}); // B starts at tick 6; term-4 rides along
    await r.world().answer(3); // tick regression: B ends synthetically, C ends at 4
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 4);
    const cSeq = vm.runInContext('lastSnapshotSeq', r.ctx);
    const held = r.issue('held-poll'); // latched poll, held then lost
    await held.lose(); // latched loss confirms C, the chain-end room
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    const records = lossRecords(r);
    assert.equal(records.length, 1);
    assert.equal(records[0].key, 'c:' + cSeq);
    assert.deepEqual(records[0].stopSet, ['term:' + mixedSeq]);
    await r.world().answer(2); // recovers past C on C's loss
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    // B's synthetic set is not confirmed by C's record; C's
    // typed set is. Checked against the sets replay itself
    // assigns the two rooms (predecessor B, chain-end C), so
    // any token collision between them fails here.
    assert.equal(vm.runInContext(
      `lossConfirmsRoom(episode, 'c:' + ${mixedSeq}, new Set(['snap:' + ${mixedSeq}]), 999, [{key: 'c:' + ${cSeq}, set: new Set(['term:' + ${mixedSeq}])}])`,
      r.ctx), false);
    assert.equal(vm.runInContext(
      `lossConfirmsRoom(episode, 'c:' + ${cSeq}, new Set(['term:' + ${mixedSeq}]), 999, [{key: 'c:' + ${mixedSeq}, set: new Set(['snap:' + ${mixedSeq}])}])`,
      r.ctx), true);
    assert.equal(vm.runInContext(
      '(() => { const o = adjudicate(episode);' +
      ' return lossConfirmsRoom(episode, o.RPredKey, o.RPredStopSet, 999,' +
      ' [{key: o.RKey, set: o.RStopSet}]); })()',
      r.ctx), false);
    assert.equal(vm.runInContext(
      '(() => { const o = adjudicate(episode);' +
      ' return lossConfirmsRoom(episode, o.RKey, o.RStopSet, 999,' +
      ' [{key: o.RPredKey, set: o.RPredStopSet}]); })()',
      r.ctx), true);
  }

  // Sol r21 variant (503 stop): room B starts from a plain
  // tick-6 snapshot; a 503 stop reporting tick 4 ends the
  // next room C after B regresses. C's stop token is
  // '503:<seq>', B's synthetic token 'snap:<seq>' — distinct
  // kinds — so C's latched loss confirms C only and a
  // tick-2 candidate recovers past C. D then ends on its
  // own 503 stop, and its loss record carries the 503
  // token.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const b = r.world();
    const bSeq = vm.runInContext('requestSeq', r.ctx);
    await b.answer(6); // B recovers at tick 6
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    const stop503 = r.issue('C-503');
    const stopSeq = vm.runInContext('requestSeq', r.ctx);
    await stop503.answer(s503(4)); // 503 stop reporting tick 4
    await r.world().answer(3); // regression: B synthetic, C ends at 4
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 4);
    const cSeq = vm.runInContext('lastSnapshotSeq', r.ctx);
    const held = r.issue('held-poll'); // latched poll, held then lost
    await held.lose(); // C confirmed by loss
    let records = lossRecords(r);
    assert.equal(records.length, 1);
    assert.equal(records[0].key, 'c:' + cSeq);
    assert.deepEqual(records[0].stopSet, ['503:' + stopSeq]);
    await r.world().answer(2); // recovers past C on C's loss
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    assert.equal(vm.runInContext(
      `lossConfirmsRoom(episode, 'c:' + ${bSeq}, new Set(['snap:' + ${bSeq}]), 999, [{key: 'c:' + ${cSeq}, set: new Set(['503:' + ${stopSeq}])}])`,
      r.ctx), false);
    assert.equal(vm.runInContext(
      `lossConfirmsRoom(episode, 'c:' + ${cSeq}, new Set(['503:' + ${stopSeq}]), 999, [{key: 'c:' + ${bSeq}, set: new Set(['snap:' + ${bSeq}])}])`,
      r.ctx), true);
    const dStop = r.issue('D-503');
    const dStopSeq = vm.runInContext('requestSeq', r.ctx);
    await dStop.answer(s503(2)); // D ends at tick 2 on its 503 stop
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('D-loss').lose(); // D confirmed by its own loss
    records = lossRecords(r);
    const dRec = records.find(rec => rec.stopSet.includes('503:' + dStopSeq));
    assert.ok(dRec);
    await r.world().answer(0); // recovers past D
    assert.match(r.roomElements.status.textContent, /^Waiting/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r21 base-room probe: the base room's record gains a
  // corrected-final termination report, typed 'term:<seq>'
  // beside the null latch token, and stays base-only: a
  // tick-2 candidate recovers past the base room on the
  // base loss, and no other room's set intersects it.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(term(10)); // base room ends at tick 10
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    const correction = r.issue('A-correction');
    const corrSeq = vm.runInContext('requestSeq', r.ctx);
    await correction.answer(term(12)); // corrected final tick 12
    await r.world().answer(3); // candidate held: base stop unconfirmed
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 12);
    await r.issue('base-loss').lose(); // base room confirmed by loss
    let records = lossRecords(r);
    assert.equal(records.length, 1);
    assert.equal(records[0].key, null);
    assert.deepEqual([...records[0].stopSet].sort(),
      [null, 'term:' + corrSeq].sort());
    const baseBodyCounter = records[0].bodyCounter;
    await r.world().answer(2); // predecessor is the regressed tick-3 room: still Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('regressed-loss').lose(); // tick-3 room confirmed by its own loss
    records = lossRecords(r);
    assert.equal(records.length, 2);
    assert.equal(records.find(rec => rec.key === null).bodyCounter,
      baseBodyCounter); // base record untouched
    await r.world().answer(2); // recovers past the tick-3 room
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r22 defect 1: one loss record confirms two rooms.
  // A ends on a tick-10 503; a tick-6 termination implies
  // room B; a /world request is held; a second tick-6
  // termination joins B as a repeat; a latched poll fails,
  // capturing {term:5, term:7} for the unsplit room. The
  // held tick-3 snapshot then splits the room: predecessor
  // B {term:5}, chain end C {term:7}. Pre-fix the record
  // intersected both sets and confirmed both, so a tick-2
  // candidate entered Live with no confirmation of C's own.
  // Identity resolution assigns the record to B (its key
  // i:<term:5 seq>); C stays unconfirmed until its own
  // latched loss, and only then does the tick-2 candidate
  // recover.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('B-term').answer(term(6)); // implied B ends at tick 6
    const bSeq = stopSeqAtTick(r, 6);
    const heldWorld = r.world(); // C's first snapshot, held
    const cSeq = vm.runInContext('requestSeq', r.ctx);
    await r.issue('C-term').answer(term(6)); // repeat report, pre-split
    const cTermSeq = vm.runInContext(
      'episode.stops.filter(s => s.tick === 6).at(-1).seq', r.ctx);
    await r.issue('split-loss').lose(); // loss captures both reports
    let records = lossRecords(r);
    assert.equal(records.length, 1);
    assert.equal(records[0].key, 'i:' + bSeq);
    assert.deepEqual([...records[0].stopSet].sort(),
      ['term:' + bSeq, 'term:' + cTermSeq].sort());
    const bBodyCounter = records[0].bodyCounter;
    await heldWorld.answer(3); // split: B {term:5}, C {term:7}
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    // The record confirms B only; C has no confirmation.
    assert.equal(vm.runInContext(
      '(() => { const o = adjudicate(episode);' +
      ' return lossConfirmsRoom(episode, o.RPredKey, o.RPredStopSet, 999,' +
      ' [{key: o.RKey, set: o.RStopSet}]); })()',
      r.ctx), true);
    assert.equal(vm.runInContext(
      '(() => { const o = adjudicate(episode);' +
      ' return lossConfirmsRoom(episode, o.RKey, o.RStopSet, 999,' +
      ' [{key: o.RPredKey, set: o.RPredStopSet}]); })()',
      r.ctx), false);
    await r.world().answer(2); // C unconfirmed: candidate held Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('C-loss').lose(); // C confirmed by its own loss
    records = lossRecords(r);
    assert.deepEqual(records.map(rec => rec.key).sort(),
      ['i:' + bSeq, 'c:' + cSeq].sort());
    assert.equal(records.find(rec => rec.key === 'i:' + bSeq).bodyCounter,
      bBodyCounter); // B's record untouched by C's loss
    await r.world().answer(2); // recovers past C on C's loss
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r22 defect 1, 503 variant: the second report is a
  // 503 whose body returns a tick-6 termination, so C's
  // stop token is '503:<seq>'. While that body is pending
  // the tick-2 candidate stays Ended; once it settles, the
  // loss record still confirms B only (C's recovery then
  // proceeds on C's own 503 receipt, a distinct path).
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('B-term').answer(term(6));
    const bSeq = stopSeqAtTick(r, 6);
    const heldWorld = r.world();
    let settleBody;
    const bodyPromise = new Promise(resolve => {settleBody = resolve;});
    const stop503 = r.issue('C-503');
    const stopSeq = vm.runInContext('requestSeq', r.ctx);
    const stopPromise = stop503.answer({status: 503, ok: false,
      json: () => bodyPromise});
    await r.issue('split-loss').lose(); // loss while 503 body pending
    await heldWorld.answer(3); // split once tick evidence lands
    await r.world().answer(2); // body pending: candidate held
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    settleBody({termination: {termination_schema: 1,
      kind: 'opg_paired_trial_termination', last_tick: 6,
      stage: 'started', trace_sha256: 'a'.repeat(64),
      reason: 'graceful_stop'}});
    await stopPromise;
    // Loss exclusivity: the record confirms B, never C.
    assert.equal(vm.runInContext(
      '(() => { const o = adjudicate(episode);' +
      ' return lossConfirmsRoom(episode, o.RPredKey, o.RPredStopSet, 999,' +
      ' [{key: o.RKey, set: o.RStopSet}]); })()',
      r.ctx), true);
    assert.equal(vm.runInContext(
      '(() => { const o = adjudicate(episode);' +
      ' return lossConfirmsRoom(episode, o.RKey, o.RStopSet, 999,' +
      ' [{key: o.RPredKey, set: o.RPredStopSet}]); })()',
      r.ctx), false);
    const records = lossRecords(r);
    assert.ok(records.some(rec => rec.key === 'i:' + bSeq));
    assert.ok(!records.some(rec => rec.key === 'i:' + stopSeq));
  }

  // Sol r22 defect 1, three-room variant: B is a candidate
  // room whose own loss stop joins its set; a held tick-3
  // snapshot and a later tick-6 termination split B from C
  // after a latched loss captured {term, loss, term} for
  // the unsplit room. The record (key c:<B start>) confirms
  // B only; C needs its own loss before the tick-2
  // candidate recovers.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const b = r.world();
    const bSeq = vm.runInContext('requestSeq', r.ctx);
    await b.answer(6); // B recovers at tick 6
    assert.match(r.roomElements.status.textContent, /^Live/);
    const heldPoll = r.issue('B-poll'); // B's poll, held
    const heldWorld = r.world(); // C's first snapshot, held
    const cSeq = vm.runInContext('requestSeq', r.ctx);
    await r.issue('B-term').answer(term(6)); // B ends at tick 6
    assert.match(r.roomElements.status.textContent, /^Ended/);
    await heldPoll.lose(); // B's loss stop joins B's set
    const cTerm = r.issue('C-term');
    const cTermSeq = vm.runInContext('requestSeq', r.ctx);
    await cTerm.answer(term(6)); // repeat report, pre-split
    await r.issue('split-loss').lose(); // captures B's whole set
    let records = lossRecords(r);
    assert.equal(records.length, 1);
    assert.equal(records[0].key, 'c:' + bSeq);
    await heldWorld.answer(3); // split: B {term, loss}, C {term:cTermSeq}
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(2); // C unconfirmed: held Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('C-loss').lose(); // C's own loss
    records = lossRecords(r);
    assert.deepEqual(records.map(rec => rec.key).sort(),
      ['c:' + bSeq, 'c:' + cSeq].sort());
    await r.world().answer(2); // recovers past C
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r22 defect 2: a corrected final tick strands a
  // synthetic room's loss record. The base room latches on
  // a tick-10 termination; a tick-6 snapshot starts room B;
  // a termination request is held; a tick-3 snapshot
  // regresses B (synthetic set {snap:5}); a latched loss
  // confirms B under c:5. The held request then returns a
  // tick-7 termination: replay ends B on that report, so
  // B's set becomes {term:6} — same room, same identity
  // c:5. Pre-fix the record {snap:5} no longer intersected
  // B's set and the tick-3 candidate stayed Ended; the
  // benign-response control recovers. Identity resolution
  // keeps B confirmed in both deliveries.
  for (const settle of ['corrected', 'benign']) {
    const r = await probeRoom();
    await r.issue('A-end').answer(term(10)); // base latch at tick 10
    const b = r.world();
    const bSeq = vm.runInContext('requestSeq', r.ctx);
    await b.answer(6); // B candidate at tick 6 (held: base unconfirmed)
    const heldTerm = r.issue('held-term');
    await r.world().answer(3); // regression: B synthetic, C candidate
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('B-loss').lose(); // B confirmed by loss under c:5
    let records = lossRecords(r);
    assert.equal(records.length, 1);
    assert.equal(records[0].key, 'c:' + bSeq);
    assert.deepEqual(records[0].stopSet, ['snap:' + bSeq]);
    if (settle === 'corrected') await heldTerm.answer(term(7));
    else await heldTerm.answer({status: 200, ok: true, json: async () => ({})});
    records = lossRecords(r);
    assert.equal(records.length, 1);
    assert.equal(records[0].key, 'c:' + bSeq);
    await r.world().answer(3); // recovers past B on B's loss
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r23 defect: tickless 503 attribution after a boundary
  // migration. The base room latches on a tick-10 503; a
  // termination request is held while a second settles at
  // tick 6, implying room X; a latched loss confirms X under
  // its boundary key. The held report then settles with the
  // same tick-6 termination: X's boundary migrates to the
  // held sequence and its set becomes {term:held, term:settled},
  // while the record stays under the old boundary — the
  // tick-3 candidate recovers through the unambiguous
  // fallback. That candidate's room then ends on a tick-6
  // termination and a tickless 503 settles. Pre-fix, endRoom
  // assigned the predecessor key/set before computing
  // confirmation, so the fallback listed X among its own
  // competitors, rejected its migrated record, and spent the
  // 503 on X: the tick-2 candidate stayed Ended. Post-fix
  // confirmation resolves against the pre-transition rooms,
  // the migrated loss confirms X, the 503 confirms the
  // candidate room, and the tick-2 candidate recovers.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const heldTerm = r.issue('held-term');
    const heldSeq = vm.runInContext('requestSeq', r.ctx);
    await r.issue('X-term').answer(term(6)); // implied X ends at tick 6
    const xSeq = stopSeqAtTick(r, 6);
    await r.issue('X-loss').lose(); // X confirmed by loss under i:xSeq
    let records = lossRecords(r);
    assert.deepEqual(records.map(rec => rec.key), ['i:' + xSeq]);
    await heldTerm.answer(term(6)); // boundary migrates to heldSeq
    records = lossRecords(r);
    assert.equal(records.length, 1);
    assert.equal(records[0].key, 'i:' + xSeq); // record keeps old boundary
    const c1 = r.world();
    const c1Seq = vm.runInContext('requestSeq', r.ctx);
    await c1.answer(3); // recovers past X through the fallback
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    await r.issue('C-term').answer(term(6)); // candidate room ends at 6
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('C-503').answer(s503()); // tickless 503 for that room
    const receiptSeq = vm.runInContext(
      'episode.stops.find(s => s.is503 && s.tick === null).receiptSeq',
      r.ctx);
    assert.equal(vm.runInContext('adjudicate(episode).RKey', r.ctx),
      'c:' + c1Seq);
    await r.world().answer(2); // recovers past the candidate room
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      receiptSeq); // 503 confirms the candidate room, not spent on X
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    // A room listed among its own competitors must not veto
    // its migrated record: the fallback excludes the queried
    // room itself from the rival set.
    assert.equal(vm.runInContext(
      `lossConfirmsRoom(episode, 'i:' + ${heldSeq},` +
      ` new Set(['term:' + ${heldSeq}, 'term:' + ${xSeq}]), 999,` +
      ` [{key: 'i:' + ${heldSeq},` +
      ` set: new Set(['term:' + ${heldSeq}, 'term:' + ${xSeq}])}])`,
      r.ctx), true);
  }

  // Sol r23 guard (identity record): the predecessor is
  // confirmed by its own identity record — no boundary
  // migration — so the tickless 503 binds the candidate room
  // exactly as in the migrated case. Identity resolution
  // short-circuits the fallback, so this passed pre-fix too;
  // it guards the reorder against breaking the identity path.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6)); // implied X ends at tick 6
    await r.issue('X-loss').lose(); // X confirmed by identity record
    await r.world().answer(3); // recovers past X
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    await r.issue('C-term').answer(term(6)); // candidate room ends at 6
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('C-503').answer(s503()); // tickless 503 for that room
    const receiptSeq = vm.runInContext(
      'episode.stops.find(s => s.is503 && s.tick === null).receiptSeq',
      r.ctx);
    await r.world().answer(2); // recovers past the candidate room
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      receiptSeq);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r23 control (predecessor genuinely unconfirmed): X
  // has no loss and no 503, so the tickless 503 binds
  // predecessor-first and is spent on X; the candidate room
  // it was requested after stays unconfirmed and the tick-2
  // candidate stays Ended until that room's own latched
  // loss confirms it.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6)); // implied X, unconfirmed
    const c1 = r.world();
    const c1Seq = vm.runInContext('requestSeq', r.ctx);
    await c1.answer(3); // predecessor unconfirmed: held Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('C-term').answer(term(6)); // candidate room ends at 6
    await r.issue('C-503').answer(s503()); // spent on X, predecessor-first
    await r.world().answer(2); // candidate room unconfirmed: held Ended
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      Infinity);
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext(
      '(() => { const o = adjudicate(episode);' +
      ' return lossConfirmsRoom(episode, o.live.predKey,' +
      ' o.live.predStopSet, 999,' +
      ' [{key: o.RPredKey, set: o.RPredStopSet}]); })()',
      r.ctx), false);
    await r.issue('C-loss').lose(); // candidate room confirmed by loss
    const records = lossRecords(r);
    assert.ok(records.some(rec => rec.key === 'c:' + c1Seq));
    await r.world().answer(2); // recovers past the candidate room
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r23 guard (migration-plus-split orphan): a loss
  // record captured against the unsplit room intersects both
  // replayed rooms and confirms neither. A tickless 503
  // settling afterward binds predecessor-first — the ending
  // room is a rival for the predecessor's confirmation, so
  // the ambiguous record cannot free the receipt to confirm
  // the ending room — and recovery waits for the ending
  // room's own fresh loss.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const earlier = r.issue('earlier'); // held termination
    await r.issue('old-boundary').answer(term(6));
    const middle = r.world(); // held snapshot
    await r.issue('second-room-stop').answer(term(6));
    await r.issue('loss').lose(); // captures the unsplit room
    await earlier.answer(term(6)); // boundary migrates; split forms
    await middle.answer(3);
    await r.world().answer(2); // ambiguous record confirms neither
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext(
      '(() => { const o = adjudicate(episode);' +
      ' return +lossConfirmsRoom(episode, o.RKey, o.RStopSet, 999,' +
      ' [{key: o.RPredKey, set: o.RPredStopSet}])' +
      ' + +lossConfirmsRoom(episode, o.RPredKey, o.RPredStopSet, 999,' +
      ' [{key: o.RKey, set: o.RStopSet}]); })()',
      r.ctx), 0);
    await r.issue('tickless').answer(s503()); // binds predecessor-first
    await r.world().answer(2); // ending room still unconfirmed
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('fresh').lose(); // ending room's own loss
    await r.world().answer(2); // recovers past the ending room
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r24 defect: consecutive rooms each keep their own
  // tickless 503. B ends on a tick-6 termination and its
  // tickless 503 confirms it, so C recovers. C then ends on
  // its own termination and tickless 503. Pre-fix, confirming
  // B scanned every later tickless receipt and consumed C's
  // as B's too, so C's confirmation skipped its own receipt
  // and D stayed Ended. Post-fix a receipt confirms only the
  // room whose interval contains it — requested after that
  // room's first snapshot and before the next room starts —
  // so D recovers on C's receipt.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(3); // B recovers
    assert.match(r.roomElements.status.textContent, /^Live/);
    await r.issue('B-term').answer(term(6)); // B ends at tick 6
    await r.issue('B-503').answer(s503()); // B's tickless 503
    const bReceipt = vm.runInContext(
      'episode.stops.find(s => s.is503 && s.tick === null).receiptSeq',
      r.ctx);
    await r.world().answer(2); // C recovers past B
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      bReceipt);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    await r.issue('C-term').answer(term(2)); // C ends at tick 2
    await r.issue('C-503').answer(s503()); // C's tickless 503
    const cReceipt = vm.runInContext(
      'episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.map(s => s.receiptSeq).find(seq => seq !== ' + bReceipt + ')',
      r.ctx);
    await r.world().answer(1); // D recovers past C on C's receipt
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      cReceipt);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r24 three-room variant: the interval binding holds
  // across successive rooms — each room's tickless 503
  // confirms that room alone, and each successor recovers
  // on its predecessor's receipt, never on an earlier one.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const receipts = [];
    const roomCycle = async (startTick, endTick, nextTick) => {
      await r.world().answer(startTick);
      assert.match(r.roomElements.status.textContent, /^Live/);
      await r.issue('term-' + endTick).answer(term(endTick));
      await r.issue('tickless-' + endTick).answer(s503());
      const receipt = vm.runInContext(
        'episode.stops.filter(s => s.is503 && s.tick === null)' +
        '.map(s => s.receiptSeq).filter(seq => !' +
        JSON.stringify(receipts) + '.includes(seq))[0]',
        r.ctx);
      receipts.push(receipt);
      await r.world().answer(nextTick);
      assert.equal(
        vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
        receipt);
      assert.match(r.roomElements.status.textContent, /^Live/);
      assert.ok(rolesEnabled(r.roomElements));
    };
    await roomCycle(3, 6, 2); // B ends at 6, C recovers
    await roomCycle(2, 4, 1); // C ends at 4, D recovers
    await roomCycle(1, 3, 2); // D ends at 3, E recovers
    assert.equal(new Set(receipts).size, 3);
  }

  // Sol r25 defect: an upward final-tick correction moves
  // the next room's start. B ends at tick 6 and its tickless
  // 503 confirms it, but B then reports a corrected final
  // tick of 9, so C's tick-7 snapshot — a same-room
  // continuation against the provisional reference 6 —
  // recovers as a distinct room against the final reference
  // 9. Pre-fix, confirming B computed the interval boundary
  // from the provisional reference, skipped C's snapshot,
  // and consumed C's tickless 503, so D stayed Ended after
  // C ended. Post-fix the boundary uses B's final
  // reference, C's receipt confirms C alone, and D recovers
  // on it.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(3); // B recovers
    assert.match(r.roomElements.status.textContent, /^Live/);
    await r.issue('B-term').answer(term(6)); // B ends at tick 6
    await r.issue('B-503').answer(s503()); // B's tickless 503
    const bReceipt = vm.runInContext(
      'episode.stops.find(s => s.is503 && s.tick === null).receiptSeq',
      r.ctx);
    await r.issue('B-corrected').answer(term(9)); // B's corrected final
    await r.world().answer(7); // C recovers past B's final tick 9
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      bReceipt);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    await r.issue('C-term').answer(term(8)); // C ends at tick 8
    await r.issue('C-503').answer(s503()); // C's tickless 503
    const cReceipt = vm.runInContext(
      'episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.map(s => s.receiptSeq).find(seq => seq !== ' + bReceipt + ')',
      r.ctx);
    await r.world().answer(2); // D recovers past C on C's receipt
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      cReceipt);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r25 permutation: a second upward correction lands
  // after C's termination but before C's tickless 503. The
  // boundary still follows B's final reference, so B spends
  // only its own receipt and D recovers on C's.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(3); // B recovers
    await r.issue('B-term').answer(term(6));
    await r.issue('B-503').answer(s503());
    const bReceipt = vm.runInContext(
      'episode.stops.find(s => s.is503 && s.tick === null).receiptSeq',
      r.ctx);
    await r.issue('B-corrected').answer(term(9));
    await r.world().answer(7); // C recovers past B
    assert.match(r.roomElements.status.textContent, /^Live/);
    await r.issue('C-term').answer(term(8)); // C ends at tick 8
    await r.issue('B-corrected-2').answer(term(10)); // late correction
    await r.issue('C-503').answer(s503()); // C's tickless 503
    const cReceipt = vm.runInContext(
      'episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.map(s => s.receiptSeq).find(seq => seq !== ' + bReceipt + ')',
      r.ctx);
    await r.world().answer(2); // D recovers past C on C's receipt
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      cReceipt);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r25 permutation: the correction is requested only
  // after C's tickless 503. C's tick-7 snapshot was judged
  // against B's provisional reference, so the chain treats
  // the later stops as B's own corrected finals and D
  // recovers on B's receipt — the boundary must not spend
  // C's receipt in a way that blocks that recovery.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(3); // B recovers
    await r.issue('B-term').answer(term(6));
    await r.issue('B-503').answer(s503());
    const bReceipt = vm.runInContext(
      'episode.stops.find(s => s.is503 && s.tick === null).receiptSeq',
      r.ctx);
    await r.world().answer(7); // judged against provisional 6
    await r.issue('C-term').answer(term(8));
    await r.issue('C-503').answer(s503());
    await r.issue('B-corrected').answer(term(9)); // late correction
    await r.world().answer(2); // D recovers past the chain end
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      bReceipt);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r25 downward control: a later stop below B's
  // reference lowers the chain through an implied room
  // instead of raising B's reference. The implied stop
  // bounds B's interval, its own ticked 503 confirms it,
  // C recovers on that receipt, and B's interval never
  // reaches C's tickless 503.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(8); // B recovers
    await r.issue('B-term').answer(term(9)); // B ends at tick 9
    await r.issue('B-503').answer(s503()); // B's tickless 503
    const bReceipt = vm.runInContext(
      'episode.stops.find(s => s.is503 && s.tick === null).receiptSeq',
      r.ctx);
    await r.issue('implied-503').answer(s503(7)); // implied room at 7
    const impliedStop = JSON.parse(vm.runInContext(
      'JSON.stringify(episode.stops.find(s => s.is503 && s.tick === 7))',
      r.ctx));
    // A ticked implied stop confirms at its request
    // sequence (its tick evidence qualifies a candidate
    // issued after the stop was requested, per the
    // equal-stops orders above); its receipt sequence is
    // the later delivery sequence and never governs here.
    assert.ok(impliedStop.receiptSeq > impliedStop.seq);
    await r.world().answer(5); // C recovers past the implied room
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      impliedStop.seq);
    assert.match(r.roomElements.status.textContent, /^Live/);
    await r.issue('C-term').answer(term(6)); // C ends at tick 6
    await r.issue('C-503').answer(s503()); // C's tickless 503
    const cReceipt = vm.runInContext(
      'episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.map(s => s.receiptSeq).find(seq => seq !== ' + bReceipt + ')',
      r.ctx);
    await r.world().answer(2); // D recovers past C on C's receipt
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      cReceipt);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r26 defect: a same-room repeat below a later
  // correction must not cut off the room's confirmation
  // interval. B ends at tick 6, corrects to 9, repeats 9,
  // then corrects to 12. Two tickless 503s are requested
  // after the repeat; the second returns first (receipt
  // sequence 10), the first returns only after C's tick-7
  // snapshot is requested (receipt sequence 12). Replay
  // joins the tick-9 repeat to B's stop set, but pre-fix
  // the boundary calculation judged the repeat against
  // the final reference 12, read it as an implied room,
  // and excluded both receipts, so the request-order
  // fallback selected receipt 12 and C stayed Ended.
  // Post-fix the repeat is attributed to B at the running
  // reference 9, the boundary sits at C's snapshot, B's
  // confirmation is receipt 10, and C recovers Live.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(3); // B recovers
    assert.match(r.roomElements.status.textContent, /^Live/);
    await r.issue('B-term').answer(term(6)); // B ends at tick 6
    await r.issue('B-corrected').answer(term(9)); // corrected final 9
    await r.issue('B-repeat').answer(term(9)); // same-room repeat
    const first503 = r.issue('B-503-a'), second503 = r.issue('B-503-b');
    await second503.answer(s503()); // second request returns first
    await r.issue('B-corrected-2').answer(term(12)); // second correction
    const cWorld = r.world(); // C's snapshot requested, held
    const cSeq = vm.runInContext('requestSeq', r.ctx);
    await first503.answer(s503()); // first request returns now
    const tickless = JSON.parse(vm.runInContext(
      'JSON.stringify(episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.sort((a, b) => a.seq - b.seq).map(s => [s.seq, s.receiptSeq]))',
      r.ctx));
    assert.equal(tickless.length, 2);
    assert.ok(tickless[1][1] < cSeq, 'early receipt precedes C');
    assert.ok(tickless[0][1] >= cSeq, 'late receipt does not precede C');
    await cWorld.answer(7); // C recovers past B's final tick 12
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      tickless[1][1]);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r26 variant: the same repeat-then-correct shape
  // with C's snapshot at tick 10, between the repeat tick
  // and the final reference. The boundary still sits at
  // C's snapshot and C recovers on receipt 10.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(3); // B recovers
    await r.issue('B-term').answer(term(6));
    await r.issue('B-corrected').answer(term(9));
    await r.issue('B-repeat').answer(term(9));
    const first503 = r.issue('B-503-a'), second503 = r.issue('B-503-b');
    await second503.answer(s503());
    await r.issue('B-corrected-2').answer(term(12));
    const cWorld = r.world();
    await first503.answer(s503());
    const tickless = JSON.parse(vm.runInContext(
      'JSON.stringify(episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.sort((a, b) => a.seq - b.seq).map(s => [s.seq, s.receiptSeq]))',
      r.ctx));
    await cWorld.answer(10); // C recovers past B's final tick 12
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      tickless[1][1]);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r26 control: a repeat exactly at the final
  // reference is this room's own report and never bounds
  // the interval, with or without a later correction.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(3); // B recovers
    await r.issue('B-term').answer(term(6));
    await r.issue('B-corrected').answer(term(9));
    await r.issue('B-repeat').answer(term(9)); // repeat at final tick 9
    await r.issue('B-503').answer(s503()); // B's tickless 503
    const bReceipt = vm.runInContext(
      'episode.stops.find(s => s.is503 && s.tick === null).receiptSeq',
      r.ctx);
    await r.world().answer(7); // C recovers past B's final tick 9
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      bReceipt);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r26 control: an implied stop below the running
  // reference still bounds the interval after a repeat and
  // a second correction. The implied room's own ticked
  // 503 confirms it, C recovers on that receipt rather
  // than B's, and B's interval never reaches C's tickless
  // 503.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(3); // B recovers
    await r.issue('B-term').answer(term(6));
    await r.issue('B-corrected').answer(term(9));
    await r.issue('B-repeat').answer(term(9));
    await r.issue('B-503').answer(s503()); // B's tickless 503
    const bReceipt = vm.runInContext(
      'episode.stops.find(s => s.is503 && s.tick === null).receiptSeq',
      r.ctx);
    await r.issue('B-corrected-2').answer(term(12));
    await r.issue('implied-503').answer(s503(7)); // implied room at 7
    const impliedStop = JSON.parse(vm.runInContext(
      'JSON.stringify(episode.stops.find(s => s.is503 && s.tick === 7))',
      r.ctx));
    // Ticked implied stop: confirmation threshold is its
    // request sequence, as in the r25 downward control.
    assert.ok(impliedStop.receiptSeq > impliedStop.seq);
    await r.world().answer(5); // C recovers past the implied room
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      impliedStop.seq);
    assert.match(r.roomElements.status.textContent, /^Live/);
    await r.issue('C-term').answer(term(6)); // C ends at tick 6
    await r.issue('C-503').answer(s503()); // C's tickless 503
    const cReceipt = vm.runInContext(
      'episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.map(s => s.receiptSeq).find(seq => seq !== ' + bReceipt + ')',
      r.ctx);
    await r.world().answer(2); // D recovers past C on C's receipt
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      cReceipt);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r26 candidate-boundary audit: a snapshot at the
  // running reference tick is a same-room continuation
  // replay never admits, so it does not start the next
  // room even when a correction requested after it raises
  // the final reference past its tick. The room stays
  // Ended on that snapshot, and a later tick-2 snapshot
  // recovers on B's receipt.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(3); // B recovers
    await r.issue('B-term').answer(term(6)); // B ends at tick 6
    await r.world().answer(6); // snapshot at the reference tick
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('B-corrected').answer(term(12)); // late correction
    await r.issue('B-503').answer(s503()); // B's tickless 503
    const bReceipt = vm.runInContext(
      'episode.stops.find(s => s.is503 && s.tick === null).receiptSeq',
      r.ctx);
    await r.world().answer(2); // D recovers past B's final tick 12
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      bReceipt);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r27 defect: predecessor-first spending consumed
  // every eligible tickless receipt. X ends at tick 6
  // unconfirmed, C's tick-3 snapshot stays Ended, C ends
  // at tick 6, and two tickless 503s follow. Pre-fix
  // confirmFor spent both receipts on X — predUnconfirmed
  // never cleared inside the scan — so C stayed
  // unconfirmed and D's tick-2 snapshot stayed Ended.
  // Post-fix exactly the earliest receipt confirms X,
  // the second confirms C, and D recovers Live on it.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6)); // X implied room, unconfirmed
    await r.world().answer(3); // C snapshot held Ended behind X
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('C-term').answer(term(6)); // C ends at tick 6
    const a = r.issue('C-503-a'), b = r.issue('C-503-b');
    await a.answer(s503());
    await r.issue('neutral').answer({status: 200, ok: true, json: async () => ({})});
    await b.answer(s503());
    const tickless = JSON.parse(vm.runInContext(
      'JSON.stringify(episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.sort((x, y) => x.seq - y.seq).map(s => [s.seq, s.receiptSeq]))',
      r.ctx));
    assert.equal(tickless.length, 2);
    assert.ok(tickless[0][1] < tickless[1][1], 'distinct receipt sequences');
    await r.world().answer(2); // D recovers past C
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      tickless[1][1]);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r27 defect, reverse delivery: the later request's
  // receipt arrives first. The predecessor still binds the
  // earliest receipt sequence and C the next one, so D
  // recovers on the later receipt sequence either way.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6));
    await r.world().answer(3); // C snapshot held Ended behind X
    assert.match(r.roomElements.status.textContent, /^Ended/);
    await r.issue('C-term').answer(term(6));
    const a = r.issue('C-503-a'), b = r.issue('C-503-b');
    await b.answer(s503()); // later request returns first
    await r.issue('neutral').answer({status: 200, ok: true, json: async () => ({})});
    await a.answer(s503());
    const tickless = JSON.parse(vm.runInContext(
      'JSON.stringify(episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.sort((x, y) => x.seq - y.seq).map(s => [s.seq, s.receiptSeq]))',
      r.ctx));
    assert.equal(tickless.length, 2);
    assert.ok(tickless[1][1] < tickless[0][1], 'reverse delivery order');
    await r.world().answer(2); // D recovers past C
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      tickless[0][1]);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r27 three receipts: X, C, and a spare requested
  // after D's snapshot. The spare sits past C's interval
  // boundary, so C's confirmation does not spend it. With
  // C confirmed by the second receipt, the spare ends D
  // instead of binding to C, and E recovers on it.
  // Pre-fix the spare bound to the still-unconfirmed C,
  // D recovered on the spare receipt itself, and E
  // stayed Ended.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6));
    await r.world().answer(3); // C snapshot held Ended behind X
    await r.issue('C-term').answer(term(6));
    const a = r.issue('C-503-a'), b = r.issue('C-503-b');
    await a.answer(s503());
    await r.issue('neutral').answer({status: 200, ok: true, json: async () => ({})});
    await b.answer(s503());
    const dWorld = r.world(); // D's snapshot requested, held
    await r.issue('D-503').answer(s503()); // spare, issued for D
    const tickless = JSON.parse(vm.runInContext(
      'JSON.stringify(episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.sort((x, y) => x.seq - y.seq).map(s => [s.seq, s.receiptSeq]))',
      r.ctx));
    assert.equal(tickless.length, 3);
    await dWorld.answer(2); // D admitted past C, ended by the spare
    assert.match(r.roomElements.status.textContent, /Room stopped cleanly/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(1); // E recovers past D on the spare receipt
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      tickless[2][1]);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r27 control: a predecessor already confirmed by
  // its own receipt spends nothing further — C recovers
  // on X's receipt and D on C's single receipt.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6));
    await r.issue('X-503').answer(s503()); // X's own tickless 503
    const xReceipt = vm.runInContext(
      'episode.stops.find(s => s.is503 && s.tick === null).receiptSeq',
      r.ctx);
    await r.world().answer(3); // C recovers past X
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      xReceipt);
    assert.match(r.roomElements.status.textContent, /^Live/);
    await r.issue('C-term').answer(term(6));
    await r.issue('C-503').answer(s503());
    const cReceipt = vm.runInContext(
      'episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.map(s => s.receiptSeq).find(seq => seq !== ' + xReceipt + ')',
      r.ctx);
    await r.world().answer(2); // D recovers past C
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      cReceipt);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r27 repeat-after-lower-candidate probe: B ends at
  // 6, corrects to 9, and its tickless 503 returns before
  // C's tick-7 snapshot. Replay reads the correction as
  // an implied room past B and resets its confirmation,
  // losing the receipt the chain had applied to B; while
  // C is live the final sweep still binds that receipt
  // to the predecessor, so C displays Live. Once the
  // post-C tick-9 report ends C inside the candidate
  // loop, that sweep binding never runs and the lost
  // predecessor confirmation resurfaces: with no receipt
  // issued for C, D correctly stays Ended — but once
  // C's own receipt arrives, B's earlier receipt must
  // confirm the predecessor instead of C's receipt being
  // spent on it, and D recovers on C's receipt.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('B-term').answer(term(6));
    await r.issue('B-corrected').answer(term(9));
    await r.issue('B-503').answer(s503());
    await r.world().answer(7); // C recovers: sweep binds B's receipt
    assert.match(r.roomElements.status.textContent, /^Live/);
    await r.issue('post-C-9').answer(term(9)); // ends C
    await r.world().answer(2); // D: C has no receipt yet
    assert.equal(vm.runInContext(
      'String(adjudicate(episode).live.confirmSeq)', r.ctx), 'Infinity');
    assert.match(r.roomElements.status.textContent, /^Ended/);
    await r.issue('C-503').answer(s503()); // C's own receipt
    const cReceipt = vm.runInContext(
      'episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.sort((x, y) => x.seq - y.seq)[1].receiptSeq',
      r.ctx);
    await r.world().answer(2); // D recovers past C
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      cReceipt);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r28 defect: the candidate loop bound tickless
  // receipts in request order, not delivery order. X ends
  // at tick 6 unconfirmed and C's tick-3 snapshot stays
  // Ended; two tickless polls are issued for C and the
  // later request's receipt arrives first. D's tick-2
  // snapshot is issued and delivered next, then the
  // earlier request's receipt arrives. Pre-fix the
  // candidate loop spent the earlier request (receipt
  // sequence 9) on X and let the later request (receipt
  // sequence 8) confirm C, so D — issued at sequence 9 —
  // recovered Live ahead of C's true confirmation.
  // Post-fix the earliest receipt confirms X, C confirms
  // at the next receipt sequence, D stays Ended because
  // its snapshot sequence is not past that confirmation,
  // and E's later snapshot recovers on it.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6)); // X implied room, unconfirmed
    await r.world().answer(3); // C snapshot held Ended behind X
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    const a = r.issue('C-503-a'), b = r.issue('C-503-b');
    await b.answer(s503()); // later request's receipt arrives first
    await r.world().answer(2); // D snapshot issued and delivered
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await a.answer(s503()); // earlier request's receipt arrives last
    const tickless = JSON.parse(vm.runInContext(
      'JSON.stringify(episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.sort((x, y) => x.seq - y.seq).map(s => [s.seq, s.receiptSeq]))',
      r.ctx));
    assert.equal(tickless.length, 2);
    assert.ok(tickless[1][1] < tickless[0][1], 'reverse delivery order');
    // C confirms at the later receipt sequence; D's
    // snapshot sequence does not pass it, so D stays Ended.
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(2); // E: D's room continues past C's confirmation
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      tickless[0][1]);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r28 defect, three receipts reverse-delivered:
  // the earliest receipt confirms X, the next confirms C,
  // and the third is consumed as C's own report without
  // lowering C's confirmation to the earliest receipt.
  // D's snapshot, issued after the first delivery but
  // before the rest, stays Ended; E recovers at the
  // second-earliest receipt sequence. Pre-fix the
  // candidate loop spent the first request on X and
  // confirmFor's interval scan then confirmed C at the
  // earliest receipt, recovering D prematurely.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6));
    await r.world().answer(3); // C snapshot held Ended behind X
    assert.match(r.roomElements.status.textContent, /^Ended/);
    const a = r.issue('C-503-a'), b = r.issue('C-503-b'), c = r.issue('C-503-c');
    await c.answer(s503()); // last request's receipt arrives first
    await r.world().answer(2); // D snapshot issued and delivered
    assert.match(r.roomElements.status.textContent, /^Ended/);
    await b.answer(s503());
    await r.issue('neutral').answer({status: 200, ok: true, json: async () => ({})});
    await a.answer(s503()); // first request's receipt arrives last
    const receipts = JSON.parse(vm.runInContext(
      'JSON.stringify(episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.map(s => s.receiptSeq).sort((x, y) => x - y))',
      r.ctx));
    assert.equal(receipts.length, 3);
    assert.ok(receipts[0] < receipts[1] && receipts[1] < receipts[2],
      'distinct receipt sequences');
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(2); // E: D's room continues past C's confirmation
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      receipts[1]);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r28 tie control, superseded by r29 defect 1:
  // two tickless receipts delivered back-to-back take
  // distinct receipt sequences in delivery order, never
  // one shared sequence broken by request order. Both
  // polls were issued after C, so the earlier-delivered
  // receipt (b) confirms X and the later-delivered one
  // (a) confirms C at its own receipt sequence; D's
  // later snapshot recovers on it — neither room is
  // stranded unconfirmed.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6));
    await r.world().answer(3); // C snapshot held Ended behind X
    assert.match(r.roomElements.status.textContent, /^Ended/);
    const a = r.issue('C-503-a'), b = r.issue('C-503-b');
    await b.answer(s503());
    await a.answer(s503()); // no request issued between the deliveries
    const tickless = JSON.parse(vm.runInContext(
      'JSON.stringify(episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.sort((x, y) => x.seq - y.seq).map(s => [s.seq, s.receiptSeq]))',
      r.ctx));
    assert.equal(tickless.length, 2);
    assert.ok(tickless[1][1] < tickless[0][1],
      'back-to-back deliveries keep distinct receipt sequences');
    await r.world().answer(2); // D recovers past C
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      tickless[0][1]);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r28 defect, continuation snapshot between the
  // tickless requests: C continues to tick 5 after the
  // first tickless poll is issued, the second poll's
  // receipt arrives first, and a tick-4 snapshot starts
  // the next room. The earliest receipt confirms X and
  // C confirms at the later receipt, so the tick-4 room
  // stays Ended until a snapshot past C's confirmation —
  // and C's final tick stays 5 in either delivery order:
  // bounding C's reference at the first poll's request
  // would drop the tick-5 continuation and strand the
  // tick-4 room as a continuation of C instead of a new
  // room past it. Pre-fix the tick-4 room recovered Live
  // on the early receipt.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6)); // X implied room, unconfirmed
    await r.world().answer(3); // C snapshot held Ended behind X
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    const a = r.issue('C-503-a');
    await r.world().answer(5); // C continuation past the first poll
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    const b = r.issue('C-503-b');
    await b.answer(s503()); // later request's receipt arrives first
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(4); // next room below C's final tick 5
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await a.answer(s503()); // earlier request's receipt arrives last
    const tickless = JSON.parse(vm.runInContext(
      'JSON.stringify(episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.sort((x, y) => x.seq - y.seq).map(s => [s.seq, s.receiptSeq]))',
      r.ctx));
    assert.equal(tickless.length, 2);
    assert.ok(tickless[1][1] < tickless[0][1], 'reverse delivery order');
    // C confirms at the later receipt sequence; the
    // tick-4 snapshot does not pass it, so it stays Ended.
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(4); // continuation past C's confirmation
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      tickless[0][1]);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Fix round 31, Defect A: a tickless receipt issued
  // before C but delivered after C's own receipt must not
  // confirm X by request order. X ends at tick 6; a poll
  // issued before C's snapshot and a poll issued after it
  // both return tickless 503s, the later request's
  // receipt first. The earliest receipt confirms X, the
  // pre-C receipt cannot confirm C, and the room past C
  // stays Ended. Pre-fix advanceBefore recorded the
  // pre-C receipt as X's confirmation without spending
  // it, the early receipt confirmed C, and the room past
  // C recovered Live.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6)); // X implied room, unconfirmed
    const pre = r.issue('pre-C-503');
    await r.world().answer(3); // C snapshot held Ended behind X
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    const post = r.issue('post-C-503');
    await post.answer(s503()); // later request's receipt arrives first
    await r.world().answer(2); // D snapshot past C
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await pre.answer(s503()); // pre-C receipt arrives last
    const tickless = JSON.parse(vm.runInContext(
      'JSON.stringify(episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.sort((x, y) => x.seq - y.seq).map(s => [s.seq, s.receiptSeq]))',
      r.ctx));
    assert.equal(tickless.length, 2);
    assert.ok(tickless[1][1] < tickless[0][1], 'reverse delivery order');
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(2); // E: C was never confirmed
    assert.equal(vm.runInContext(
      'String(adjudicate(episode).live.confirmSeq)', r.ctx), 'Infinity');
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
  }

  // Fix round 31, Defect B: a loss contradicted by C's
  // continuation snapshot confirms X, so C's receipt ends
  // C instead of being spent on X. X ends at tick 6, C's
  // tick-3 snapshot is held, X's poll loses, C continues
  // to tick 5 (the body that contradicts the loss), and
  // C's tickless receipt arrives. The tick-4 room past C
  // recovers on C's confirmation. Pre-fix the binding
  // judged the loss at C's first snapshot, before the
  // contradiction, spent the receipt on X, and every
  // later room stayed Ended.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6)); // X implied room, unconfirmed
    await r.world().answer(3); // C snapshot held Ended behind X
    assert.match(r.roomElements.status.textContent, /^Ended/);
    const receipt = r.issue('C-503');
    await r.issue('X-loss').lose(); // X loss record
    await r.world().answer(5); // C continuation contradicts the loss
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await receipt.answer(s503()); // ends C at its receipt sequence
    const cReceipt = vm.runInContext(
      'episode.stops.find(s => s.is503 && s.tick === null).receiptSeq',
      r.ctx);
    await r.world().answer(4); // D recovers past C
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      cReceipt);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    await r.world().answer(4); // E continues Live
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Fix round 31, Defect B with C ended by its own
  // termination report: the loss is contradicted by C's
  // continuation, C then ends at tick 5, and C's receipt
  // confirms C instead of being spent on the
  // loss-confirmed X. Pre-fix confirmFor judged the loss
  // at C's first snapshot and spent the receipt on X,
  // stranding the tick-4 room Ended.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6)); // X implied room, unconfirmed
    await r.world().answer(3); // C snapshot held Ended behind X
    const receipt = r.issue('C-503');
    await r.issue('X-loss').lose(); // X loss record
    await r.world().answer(5); // C continuation contradicts the loss
    await r.issue('C-term').answer(term(5)); // C ends at tick 5
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await receipt.answer(s503()); // confirms C
    const cReceipt = vm.runInContext(
      'episode.stops.find(s => s.is503 && s.tick === null).receiptSeq',
      r.ctx);
    await r.world().answer(4); // D recovers past C
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      cReceipt);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Fix round 31, Defect C: an implied room that ran
  // past C's final tick bounds C's interval. C ends at
  // tick 6, an implied room ends at tick 8, a tick-9
  // snapshot follows, and a tickless receipt issued
  // after the tick-8 stop confirms the implied room, so
  // the tick-2 room recovers. Pre-fix the interval scan
  // required the implied stop below C's final tick, the
  // receipt was consumed as C's confirmation, and the
  // tick-2 room stayed Ended.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(3); // C recovers
    assert.match(r.roomElements.status.textContent, /^Live/);
    await r.issue('C-term').answer(term(6)); // C ends at tick 6
    assert.match(r.roomElements.status.textContent, /^Ended/);
    await r.issue('Y-term').answer(term(8)); // implied room past C's final
    await r.world().answer(9); // snapshot past the implied room
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('Y-503').answer(s503()); // confirms the implied room
    const yReceipt = vm.runInContext(
      'episode.stops.find(s => s.is503 && s.tick === null).receiptSeq',
      r.ctx);
    await r.world().answer(2); // D recovers past the implied room
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      yReceipt);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Fix round 31, Defect D: receipts spend on the
  // earliest unconfirmed room in the chain, not only
  // the immediate predecessor. X ends at tick 6 and Y at
  // tick 5, both unconfirmed; C's tick-3 snapshot is
  // held, and three receipts arrive interleaved with
  // tick-2 snapshots. The receipts confirm X, then Y,
  // then C, so the snapshot issued at C's confirmation
  // sequence stays Ended and the next recovers. Pre-fix
  // the first receipt spent on Y, X was never confirmed,
  // C confirmed one receipt early, and the snapshot at
  // the confirmation sequence recovered Live.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6)); // X implied room, unconfirmed
    await r.issue('Y-term').answer(term(5)); // Y implied room, unconfirmed
    await r.world().answer(3); // C snapshot held Ended behind Y
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    const r1 = r.issue('r1'), r2 = r.issue('r2'), r3 = r.issue('r3');
    const d = r.world();
    await r1.answer(s503()); // confirms X
    await d.answer(2);
    assert.match(r.roomElements.status.textContent, /^Ended/);
    const e = r.world();
    await r2.answer(s503()); // confirms Y
    await e.answer(2);
    assert.match(r.roomElements.status.textContent, /^Ended/);
    const f = r.world();
    await r3.answer(s503()); // confirms C at this receipt sequence
    const tickless = JSON.parse(vm.runInContext(
      'JSON.stringify(episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.sort((x, y) => x.seq - y.seq).map(s => [s.seq, s.receiptSeq]))',
      r.ctx));
    assert.equal(tickless.length, 3);
    await f.answer(2); // issued at C's confirmation sequence: Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(2); // G recovers past C
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      tickless[2][1]);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Fix round 31, Defect D with three implied rooms:
  // X, Y, and Z end at ticks 6, 5, and 4 unconfirmed,
  // and four receipts confirm X, Y, Z, then C in chain
  // order, so the snapshot issued at C's confirmation
  // sequence stays Ended and the next recovers.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6));
    await r.issue('Y-term').answer(term(5));
    await r.issue('Z-term').answer(term(4));
    await r.world().answer(3); // C snapshot held Ended behind Z
    assert.match(r.roomElements.status.textContent, /^Ended/);
    const r1 = r.issue('r1'), r2 = r.issue('r2'),
      r3 = r.issue('r3'), r4 = r.issue('r4');
    const d = r.world();
    await r1.answer(s503()); // confirms X
    await d.answer(2);
    assert.match(r.roomElements.status.textContent, /^Ended/);
    const e = r.world();
    await r2.answer(s503()); // confirms Y
    await e.answer(2);
    assert.match(r.roomElements.status.textContent, /^Ended/);
    const f = r.world();
    await r3.answer(s503()); // confirms Z
    await f.answer(2);
    assert.match(r.roomElements.status.textContent, /^Ended/);
    const g = r.world();
    await r4.answer(s503()); // confirms C at this receipt sequence
    const tickless = JSON.parse(vm.runInContext(
      'JSON.stringify(episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.sort((x, y) => x.seq - y.seq).map(s => [s.seq, s.receiptSeq]))',
      r.ctx));
    assert.equal(tickless.length, 4);
    await g.answer(2); // issued at C's confirmation sequence: Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(2); // H recovers past C
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      tickless[3][1]);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Fix round 31, Defect D with the base room as
  // grandparent: the base room ends by termination with
  // no 503 confirmation, X ends at tick 6 unconfirmed,
  // and three receipts confirm the base room, then X,
  // then C, so the snapshot issued at C's confirmation
  // sequence stays Ended and the next recovers. Pre-fix
  // the first receipt spent on X and C confirmed one
  // receipt early.
  {
    const r = await probeRoom();
    await r.issue('A-term').answer(term(10)); // base room, no 503 confirmation
    await r.issue('X-term').answer(term(6)); // X implied room, unconfirmed
    await r.world().answer(3); // C snapshot held Ended behind X
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    const r1 = r.issue('r1'), r2 = r.issue('r2'), r3 = r.issue('r3');
    const d = r.world();
    await r1.answer(s503()); // confirms the base room
    await d.answer(2);
    assert.match(r.roomElements.status.textContent, /^Ended/);
    const e = r.world();
    await r2.answer(s503()); // confirms X
    await e.answer(2);
    assert.match(r.roomElements.status.textContent, /^Ended/);
    const f = r.world();
    await r3.answer(s503()); // confirms C at this receipt sequence
    const tickless = JSON.parse(vm.runInContext(
      'JSON.stringify(episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.sort((x, y) => x.seq - y.seq).map(s => [s.seq, s.receiptSeq]))',
      r.ctx));
    assert.equal(tickless.length, 3);
    await f.answer(2); // issued at C's confirmation sequence: Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(2); // G recovers past C
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      tickless[2][1]);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Fix round 32: an implied predecessor closes where the
  // room after it ran past its final tick. X ends at tick
  // 6; C ends at tick 3 and a corrected final report
  // raises C to tick 8, past X. A receipt requested after
  // the corrected final confirms C, never X, so the
  // tick-2 room recovers. Pre-fix confirmFor spent the
  // receipt on X without an interval bound and the tick-2
  // room stayed Ended.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6)); // X implied room, unconfirmed
    await r.world().answer(3); // C snapshot held Ended behind X
    assert.match(r.roomElements.status.textContent, /^Ended/);
    await r.issue('C-term').answer(term(3)); // C ends at tick 3
    await r.issue('C-corrected').answer(term(8)); // C final tick 8, past X
    const receipt = r.issue('C-503');
    await receipt.answer(s503()); // confirms C, X already closed
    const cReceipt = vm.runInContext(
      'episode.stops.find(s => s.is503 && s.tick === null).receiptSeq',
      r.ctx);
    await r.world().answer(2); // D recovers past C
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      cReceipt);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Fix round 32: the interval close scans every later
  // room, not only the immediate next one. X ends at tick
  // 6, an implied room ends at tick 4, and C ends at tick
  // 3 with a corrected final at tick 8. C ran past both
  // earlier rooms, so C's receipt confirms C and the
  // tick-2 room recovers. Pre-fix the bound looked only
  // at the tick-4 room, X stayed unbounded, and the
  // receipt was spent on X.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6)); // X implied room, unconfirmed
    await r.issue('I-term').answer(term(4)); // implied room, unconfirmed
    await r.world().answer(3); // C snapshot held Ended behind I
    assert.match(r.roomElements.status.textContent, /^Ended/);
    await r.issue('C-term').answer(term(3)); // C ends at tick 3
    await r.issue('C-corrected').answer(term(8)); // C final tick 8, past X and I
    const receipt = r.issue('C-503');
    await receipt.answer(s503()); // confirms C
    const cReceipt = vm.runInContext(
      'episode.stops.find(s => s.is503 && s.tick === null).receiptSeq',
      r.ctx);
    await r.world().answer(2); // D recovers past C
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      cReceipt);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Fix round 32: an implied chain room closes where a
  // later implied room ran past its final tick, even when
  // the later room's receipt is delivered first. C ends
  // at tick 3, an implied room ends at tick 2, a second
  // implied room ends at tick 5, and a tick-7 snapshot
  // follows. The receipt requested after the tick-5 stop
  // confirms the tick-5 room and the tick-4 room
  // recovers, although the receipt requested after the
  // tick-2 stop was delivered later. Pre-fix the tick-5
  // receipt was spent on the tick-2 room and the tick-4
  // room stayed Ended.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6)); // X implied room, unconfirmed
    await r.world().answer(3); // C snapshot held Ended behind X
    await r.issue('C-term').answer(term(3)); // C ends at tick 3
    await r.issue('I1-term').answer(term(2)); // implied room at tick 2
    const early = r.issue('I1-503'); // requested after the tick-2 stop
    await r.issue('I2-term').answer(term(5)); // implied room at tick 5
    const late = r.issue('I2-503'); // requested after the tick-5 stop
    await r.world().answer(7); // snapshot above the tick-5 reference
    await late.answer(s503()); // delivered first: confirms the tick-5 room
    await early.answer(s503()); // delivered last: confirms the tick-2 room
    const lateReceipt = vm.runInContext(
      'Math.min(...episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.map(s => s.receiptSeq))', r.ctx);
    await r.world().answer(4); // E recovers past the tick-5 room
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      lateReceipt);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Fix round 32: the next room may start before the
  // ending stop was requested, and tickless end stops
  // follow delivery order. X is confirmed, C's snapshot
  // and the tick-2 snapshot past C are both held, and two
  // receipts requested after the tick-2 snapshot arrive
  // in reverse request order. The earlier-delivered
  // receipt ends C and the later-delivered one ends the
  // tick-2 room, so no room is live. Pre-fix the
  // request-order scan ended C with the later-delivered
  // receipt and consumed the earlier-delivered one as
  // C's confirmation, leaving the tick-2 room live.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6)); // X implied room, unconfirmed
    await r.world().answer(3); // C snapshot held Ended behind X
    const pre = r.issue('X-503');
    await pre.answer(s503()); // confirms X
    const d = r.world(); // D snapshot requested before C ends
    const r1 = r.issue('r1'), r2 = r.issue('r2');
    await r2.answer(s503()); // delivered first: ends C
    await r1.answer(s503()); // delivered second: ends D
    await d.answer(2);
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('adjudicate(episode).live === null', r.ctx),
      true);
    await r.world().answer(2); // E: D already ended, nothing recovers
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
  }

  // Fix round 33: a confirmed intermediate room still closes
  // the implied room before it. X ends at tick 4; C ends at
  // tick 5, past X, and C's receipt confirms C. D then ends
  // on its own tickless receipt: that receipt confirms D,
  // never X, because C ran past X however the receipts were
  // timed, so the tick-1 room recovers. Pre-fix confirmFor
  // bounded X only by the rooms still unconfirmed and D's
  // own final tick, spent D's receipt on X, and the tick-1
  // room stayed Ended with no evidence left to confirm D.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(4)); // X implied room, unconfirmed
    await r.world().answer(3); // C snapshot held Ended behind X
    assert.match(r.roomElements.status.textContent, /^Ended/);
    await r.issue('C-term').answer(term(5)); // C ends at tick 5, past X
    await r.world().answer(2); // D snapshot held behind C
    const cReceipt = r.issue('C-503');
    await cReceipt.answer(s503()); // confirms C
    const dReceipt = r.issue('D-503');
    await dReceipt.answer(s503()); // ends and confirms D
    const dReceiptSeq = vm.runInContext(
      'Math.max(...episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.map(s => s.receiptSeq))', r.ctx);
    await r.world().answer(1); // E recovers past D
    assert.equal(vm.runInContext('adjudicate(episode).live.confirmSeq', r.ctx),
      dReceiptSeq);
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Fix round 33: the same close through a regression-ended
  // intermediate room and two implied predecessors. X ends
  // at tick 6 and Y at tick 4; C ends at tick 3 with a
  // corrected final at tick 8 and its receipt confirms C.
  // D ends on termination evidence and its own receipt
  // confirms D — X and Y closed at C's first snapshot even
  // though C is already confirmed — so the tick-1 room
  // recovers. Pre-fix D's receipt was spent on X.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6)); // X implied room, unconfirmed
    await r.issue('Y-term').answer(term(4)); // Y implied room, unconfirmed
    await r.world().answer(3); // C snapshot held Ended behind Y
    assert.match(r.roomElements.status.textContent, /^Ended/);
    await r.issue('C-term').answer(term(3)); // C ends at tick 3
    await r.issue('C-corrected').answer(term(8)); // C final tick 8, past X and Y
    await r.issue('C-503').answer(s503()); // confirms C
    await r.world().answer(2); // D recovers past C
    assert.match(r.roomElements.status.textContent, /^Live/);
    await r.issue('D-term').answer(term(2)); // D ends, unconfirmed
    assert.match(r.roomElements.status.textContent, /^Ended/);
    await r.issue('D-503').answer(s503()); // confirms D, never X or Y
    await r.world().answer(1); // E recovers past D
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Fix round 33: a stop issued before a room's first
  // snapshot can still end that room, and its tick closes
  // earlier implied rooms. X ends at tick 6; a tick-8 stop
  // is requested before C's tick-3 snapshot and ends C at
  // tick 8. C's receipt confirms C, D's receipt confirms
  // D, and the tick-1 room recovers. Pre-fix the tick-8
  // stop was invisible to the eventual-final scan, D's
  // receipt was spent on X, and the tick-1 room stayed
  // Ended.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6)); // X implied room, unconfirmed
    const t8 = r.issue('T8'); // requested before C's snapshot
    await r.world().answer(3); // C snapshot held Ended behind X
    await t8.answer(term(8)); // ends C at tick 8, past X
    await r.issue('C-503').answer(s503()); // confirms C
    await r.world().answer(2); // D recovers past C
    assert.match(r.roomElements.status.textContent, /^Live/);
    await r.issue('D-term').answer(term(2)); // D ends, unconfirmed
    await r.issue('D-503').answer(s503()); // confirms D, never X
    await r.world().answer(1); // E recovers past D
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Fix round 33: snapshots delivered out of request order
  // are still room evidence. C's tick-3 and tick-5
  // snapshots and D's tick-2 snapshot are requested in
  // that order but delivered in reverse; C's first
  // snapshot still fixes C's start boundary, so the two
  // receipts confirm C and D and the tick-1 room recovers.
  // Pre-fix the tick-3 and tick-5 snapshots were dropped
  // as stale once the tick-2 snapshot had been applied,
  // and the tick-1 room stayed Ended.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(4)); // X implied room, unconfirmed
    const c3 = r.world(), c5 = r.world(), d2 = r.world();
    const r1 = r.issue('r1'), r2 = r.issue('r2');
    await d2.answer(2); // delivered first
    await c5.answer(5);
    await c3.answer(3); // C's first snapshot, delivered last
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r1.answer(s503()); // confirms C
    await r2.answer(s503()); // ends and confirms D
    await r.world().answer(1); // E recovers past D
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Fix round 33: a snapshot requested after a tickless
  // receipt was delivered never raises the final tick
  // that receipt is judged against. X ends at tick 4;
  // C's tickless receipt is judged at C's last known tick
  // 3, below X, so the receipt binds X first and C stays
  // live: the tick-5 snapshot requested after that
  // receipt recovers C past X instead of C ending at
  // tick 3 with its own receipt spent on X. D then ends
  // C by regression at tick 5; D's first receipt binds
  // C, its candidate predecessor, and D's own receipt
  // then confirms D so the tick-1 room recovers. Pre-fix
  // the tick-5 snapshot raised C's eventual final to 5
  // for the binding bound, the receipt ended C at tick
  // 3 unconfirmed, and the tick-5 snapshot stayed Ended.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(4)); // X implied room, unconfirmed
    await r.world().answer(3); // C snapshot held Ended behind X
    await r.issue('r1').answer(s503()); // binds X at C's tick 3
    await r.world().answer(5); // C recovers past X on r1
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    await r.world().answer(2); // D regression ends C at tick 5
    assert.match(r.roomElements.status.textContent, /^Ended/);
    await r.issue('D-term').answer(term(2)); // D ends, unconfirmed
    await r.issue('r2').answer(s503()); // binds C, the candidate predecessor
    await r.world().answer(1); // E: D still unconfirmed
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.issue('r3').answer(s503()); // D's own receipt confirms D
    await r.world().answer(1); // E recovers past D
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r29 defect 1: back-to-back tickless deliveries
  // must not share a receipt sequence. Poll A is issued
  // before C's snapshot and poll B after it; B's 503 is
  // delivered before A's with no request issued between
  // the deliveries. B's earlier receipt confirms X; A
  // was issued before C, so C stays unconfirmed and the
  // fresh tick-2 snapshot holds Ended. Pre-fix both
  // receipts took the issue counter's current value, the
  // request-order tie-break spent A on X and B on C, and
  // the page went Live; inserting an unrelated request
  // between the deliveries flipped it back to Ended.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6)); // X implied room, unconfirmed
    const a = r.issue('A'); // issued before C
    await r.world().answer(3); // C snapshot held Ended behind X
    assert.match(r.roomElements.status.textContent, /^Ended/);
    const b = r.issue('B'); // issued after C
    await b.answer(s503()); // B delivered first
    await a.answer(s503()); // A delivered back-to-back, no request between
    const tickless = JSON.parse(vm.runInContext(
      'JSON.stringify(episode.stops.filter(s => s.is503 && s.tick === null)' +
      '.sort((x, y) => x.seq - y.seq).map(s => [s.seq, s.receiptSeq]))',
      r.ctx));
    assert.equal(tickless.length, 2);
    assert.ok(tickless[1][1] < tickless[0][1],
      'back-to-back deliveries keep distinct receipt sequences');
    await r.world().answer(2); // fresh snapshot: C never confirmed
    assert.equal(vm.runInContext(
      'String(adjudicate(episode).live.confirmSeq)', r.ctx), 'Infinity');
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
  }

  // Sol r29 defect 2: a closed predecessor must not
  // consume a later room's confirmation. C ends at tick
  // 3 with a corrected final at tick 8, past X, and C's
  // receipt confirms C; the page recovers into D. D ends
  // at tick 2 and D's own tickless receipt confirms D —
  // X closed at C's first snapshot even though C is
  // already confirmed — so the tick-1 snapshot recovers.
  // Pre-fix the later replay omitted confirmed C from
  // the rooms that closed X, spent D's receipt on X,
  // and the page stayed Ended.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(6)); // X implied room, unconfirmed
    await r.world().answer(3); // C snapshot held Ended behind X
    assert.match(r.roomElements.status.textContent, /^Ended/);
    await r.issue('C-term').answer(term(3)); // C ends at tick 3
    await r.issue('C-corrected').answer(term(8)); // C final tick 8, past X
    await r.issue('C-503').answer(s503()); // confirms C
    await r.world().answer(2); // D recovers past C
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    await r.issue('D-term').answer(term(2)); // D ends, unconfirmed
    assert.match(r.roomElements.status.textContent, /^Ended/);
    await r.issue('D-503').answer(s503()); // confirms D, never X
    await r.world().answer(1); // E recovers past D
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r29 defect 3: a successful continuation must not
  // retroactively end a recovered room. X ends at tick
  // 4; C's tickless receipt binds X at C's tick 3 and
  // the next tick-3 snapshot recovers C Live. The same
  // room's tick-5 snapshot, with no intervening stop or
  // loss, keeps the page Live at tick 5: the snapshot
  // was requested after the receipt was delivered, so
  // it never raises the final tick that receipt is
  // judged against. Pre-fix (fix32) replay used the
  // tick-5 snapshot to close X's interval retroactively,
  // reassigned the spent receipt as C's stop at tick 3,
  // and flipped the page to Ended.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('X-term').answer(term(4)); // X implied room, unconfirmed
    await r.world().answer(3); // C snapshot held Ended behind X
    assert.match(r.roomElements.status.textContent, /^Ended/);
    await r.issue('C-503').answer(s503()); // binds X at C's tick 3
    await r.world().answer(3); // C recovers Live
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    await r.world().answer(5); // same room continues past X's final tick
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    assert.equal(vm.runInContext('lastLiveTick', r.ctx), 5);
  }

  // Sol r30 defect 1: a candidate room's corrected-final
  // 503 must not admit a snapshot issued before the
  // receipt was delivered. C recovers at tick 3 and ends
  // on a termination at tick 3; C's corrected-final 503
  // (final tick 8) is issued, then D's tick-2 snapshot is
  // issued, then the 503 is delivered. D was issued
  // before the confirmation existed, so D holds Ended;
  // only a snapshot issued after the delivery recovers.
  // Pre-fix the corrected-final branch recorded the
  // stop's request sequence as the threshold and D went
  // Live. (The request-sequence threshold remains for
  // implied stops under the XYS rule; C is a candidate
  // room, so its confirmation is its receipt sequence.)
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(3); // C recovers Live
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    await r.issue('C-term').answer(term(3)); // C ends, unconfirmed
    assert.match(r.roomElements.status.textContent, /^Ended/);
    const corrected = r.issue('C-corrected'); // issued before D
    const d = r.world(); // D issued before the receipt arrives
    await corrected.answer(s503(8)); // C's corrected final tick 8
    await d.answer(2); // D predates the confirmation: holds Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(2); // issued after the receipt: recovers
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r31 defect: a corrected-final 503's confirmation
  // threshold follows the generation of the room whose
  // final tick it corrects, never the generation of the
  // ending report replayed alongside it. C's ending poll
  // is issued in A's generation; C's snapshot then
  // recovers, and C's corrected-final 503 is issued in
  // C's generation before the ending poll delivers.
  // The 503 is C's own report, so it confirms at its
  // receipt sequence and D, issued before that receipt,
  // holds Ended. Pre-fix replay took the room's
  // generation from the ending report in C's stop set
  // (A's generation), treated C's own 503 as an
  // earlier-generation report, and admitted D at the
  // 503's request sequence.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const c = r.world(); // C's snapshot issued
    const cTerm = r.issue('C-term'); // ending poll, A's generation
    await c.answer(3); // C recovers Live
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    const corrected = r.issue('C-corrected'); // C's generation
    const d = r.world(); // D issued before the receipt arrives
    await cTerm.answer(term(3)); // C ends, unconfirmed
    await corrected.answer(s503(8)); // C's corrected final tick 8
    await d.answer(2); // D predates the confirmation: holds Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(2); // issued after the receipt: recovers
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r31 defect, inverse: both of C's reports are
  // issued in A's generation, before C's snapshot
  // delivers. The corrected-final 503 is then an
  // earlier-generation report re-attributed to C only
  // to raise its final tick; it confirms nothing about
  // C at its receipt, so its threshold stays its
  // request sequence and D, issued after it was
  // requested, recovers once every poll settles.
  // Pre-fix replay took the room's generation from the
  // ending report (also A's generation), matched the
  // 503 against it, and held D Ended at the receipt
  // sequence.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const c = r.world(); // C's snapshot issued
    const cTerm = r.issue('C-term'); // A's generation
    const corrected = r.issue('C-corrected'); // A's generation
    await c.answer(3); // C recovers Live
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    const d = r.world(); // D issued after the 503 was requested
    await cTerm.answer(term(3)); // C ends, unconfirmed
    await corrected.answer(s503(8)); // corrected final tick 8
    await d.answer(2); // judged on the settled evidence: recovers
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r32 defect: replay loses a generation when a
  // room briefly goes Live without issuing a request.
  // C's snapshot, termination poll, corrected-final
  // request, and D's snapshot are all issued in A's
  // generation; C's snapshot then delivers and C goes
  // Live in generation 1, but nothing is issued while
  // C is live. C ends and D recovers in generation 2,
  // so D's own corrected-final 503 confirms at its
  // receipt sequence and E, issued before that
  // receipt, holds Ended. Pre-fix replay required a
  // request issued in C's generation as evidence C
  // applied, omitted C from the generation count,
  // assigned D generation 1, and admitted E at the
  // 503's request sequence.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const c = r.world(); // C's snapshot issued
    const cTerm = r.issue('C-term'); // A's generation
    const c503 = r.issue('C-corrected'); // A's generation
    const d = r.world(); // D's snapshot issued, A's generation
    await c.answer(6); // C recovers Live, generation 1
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    await cTerm.answer(term(6)); // C ends, unconfirmed
    await c503.answer(s503(8)); // C's corrected final tick 8
    await d.answer(3); // D recovers Live, generation 2
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    const dTerm = r.issue('D-term'); // D's generation
    const d503 = r.issue('D-corrected'); // D's generation
    const e = r.world(); // E issued before the receipt arrives
    await dTerm.answer(term(3)); // D ends, unconfirmed
    await d503.answer(s503(5)); // D's corrected final tick 5
    await e.answer(2); // E predates the confirmation: holds Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(2); // issued after the receipt: recovers
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r32 control: C's termination is delivered
  // before its snapshot, so C never applies and D
  // recovers in generation 1. Replay agrees, and E
  // stays Ended until a fresh snapshot is issued
  // after D's 503 receipt.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const c = r.world(); // C's snapshot issued
    const cTerm = r.issue('C-term'); // A's generation
    const c503 = r.issue('C-corrected'); // A's generation
    const d = r.world(); // D's snapshot issued, A's generation
    await cTerm.answer(term(6)); // C ends before it applies
    await c.answer(6); // snapshot arrives too late: stays Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await c503.answer(s503(8)); // C's corrected final tick 8
    await d.answer(3); // D recovers Live, generation 1
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    const dTerm = r.issue('D-term'); // D's generation
    const d503 = r.issue('D-corrected'); // D's generation
    const e = r.world(); // E issued before the receipt arrives
    await dTerm.answer(term(3)); // D ends, unconfirmed
    await d503.answer(s503(5)); // D's corrected final tick 5
    await e.answer(2); // E predates the confirmation: holds Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(2); // issued after the receipt: recovers
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r33 defect: replay loses a generation when a
  // later-requested snapshot arrives first. C's tick-5
  // and tick-6 snapshots, its termination and
  // corrected-final polls, and D's snapshot are all
  // issued in A's generation. Tick 6 delivers first
  // and C goes Live in generation 1; C's termination
  // delivers, then the delayed tick-5 snapshot
  // revises C's start boundary. The revision must
  // preserve the generation C already entered, so D
  // recovers in generation 2 and D's own
  // corrected-final 503 confirms at its receipt
  // sequence: E, issued before that receipt, holds
  // Ended and a fresh snapshot issued after it
  // recovers. Pre-fix replay judged C's application
  // by the snapshot at the revised start boundary
  // alone; tick 5 delivered after C's termination,
  // so C dropped out of the generation count, D took
  // generation 1, D's 503 failed to confirm D, and
  // the fresh snapshot stayed Ended.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const c5 = r.world(); // C's tick-5 snapshot issued
    const c6 = r.world(); // C's tick-6 snapshot issued
    const cTerm = r.issue('C-term'); // A's generation
    const c503 = r.issue('C-corrected'); // A's generation
    const d = r.world(); // D's snapshot issued, A's generation
    await c6.answer(6); // later-requested first: C Live, generation 1
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    await cTerm.answer(term(6)); // C ends, unconfirmed
    await c5.answer(5); // delayed first snapshot: boundary revises
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await c503.answer(s503(8)); // C's corrected final tick 8
    await d.answer(3); // D recovers Live, generation 2
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    const dTerm = r.issue('D-term'); // D's generation
    const d503 = r.issue('D-corrected'); // D's generation
    const e = r.world(); // E issued before the receipt arrives
    await dTerm.answer(term(3)); // D ends, unconfirmed
    await d503.answer(s503(5)); // D's corrected final tick 5
    await e.answer(2); // E predates the confirmation: holds Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(2); // issued after the receipt: recovers
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r33 control: both of C's snapshots deliver
  // after C's termination, so no snapshot of C's
  // applied it and D recovers in generation 1. E
  // stays Ended until a fresh snapshot is issued
  // after D's 503 receipt.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const c5 = r.world(); // C's tick-5 snapshot issued
    const c6 = r.world(); // C's tick-6 snapshot issued
    const cTerm = r.issue('C-term'); // A's generation
    const c503 = r.issue('C-corrected'); // A's generation
    const d = r.world(); // D's snapshot issued, A's generation
    await cTerm.answer(term(6)); // C ends before it applies
    await c6.answer(6); // both snapshots too late: stays Ended
    await c5.answer(5);
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await c503.answer(s503(8)); // C's corrected final tick 8
    await d.answer(3); // D recovers Live, generation 1
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    const dTerm = r.issue('D-term'); // D's generation
    const d503 = r.issue('D-corrected'); // D's generation
    const e = r.world(); // E issued before the receipt arrives
    await dTerm.answer(term(3)); // D ends, unconfirmed
    await d503.answer(s503(5)); // D's corrected final tick 5
    await e.answer(2); // E predates the confirmation: holds Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(2); // issued after the receipt: recovers
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r34 defect: a stop report supplies the
  // evidence used to assign itself to the next room.
  // Same evidence as the r33 case, but D's snapshot
  // is requested before C's corrected-final poll.
  // The end-search guard estimated D's eventual
  // final including C's tick-8 503, raising it to
  // 8, then excluded that same report from C: D
  // stayed Ended. Attribution to the next room now
  // requires independent evidence — the estimate
  // excludes the report being attributed — so C's
  // 503 confirms C at tick 8 and D recovers Live
  // in generation 2.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const c5 = r.world(); // C's tick-5 snapshot issued
    const c6 = r.world(); // C's tick-6 snapshot issued
    const cTerm = r.issue('C-term'); // A's generation
    const d = r.world(); // D's snapshot issued before C's corrected poll
    const c503 = r.issue('C-corrected'); // A's generation
    await c6.answer(6); // later-requested first: C Live, generation 1
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    await cTerm.answer(term(6)); // C ends, unconfirmed
    await c5.answer(5); // delayed first snapshot: boundary revises
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await c503.answer(s503(8)); // C's corrected final tick 8
    await d.answer(3); // D recovers Live, generation 2
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    const dTerm = r.issue('D-term'); // D's generation
    const d503 = r.issue('D-corrected'); // D's generation
    const e = r.world(); // E issued before the receipt arrives
    await dTerm.answer(term(3)); // D ends, unconfirmed
    await d503.answer(s503(5)); // D's corrected final tick 5
    await e.answer(2); // E predates the confirmation: holds Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await r.world().answer(2); // issued after the receipt: recovers
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r34 residual (a): the eventual-final
  // correction scan skipped reports requested
  // before the room started, understating the
  // final tick when the ending report and its
  // correction both predate the first snapshot.
  // Synthetic episode: implied room I ends at
  // tick 4; D's tick-3 ending report and tick-5
  // correction are both requested before D's
  // tick-3 snapshot, so D eventually ran past
  // I's final tick and I's interval closes at
  // D's start. A tickless 503 requested after D
  // started therefore confirms D, and E
  // recovers. Pre-fix D's final read 3, I's
  // interval stayed open, the tickless receipt
  // was spent on I, and D stayed unconfirmed.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 20, tick: 3, gen: 0},
          {seq: 30, tick: 2, gen: 1}],
        stops: [{seq: 6, tick: 4, gen: 0},
          {seq: 15, tick: 3, gen: 1},
          {seq: 16, tick: 5, is503: true, gen: 1, receiptSeq: 16},
          {seq: 25, tick: null, is503: true, gen: 1, receiptSeq: 25}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        confirmSeq: o.live ? o.live.confirmSeq : null,
        key: o.RKey};
    })()`, r.ctx);
    assert.equal(out.liveStart, 30); // E recovers past D
    assert.equal(out.confirmSeq, 25); // tickless confirms D, not I
  }

  // Sol r35 defect (fix39 residual (a) adjudicated
  // blocking): the earlier-generation span guard
  // leaves a stopped replacement room Live. A is
  // confirmed at tick 10; B's snapshot is requested,
  // then a poll is issued while the snapshot is
  // pending (generation 0 tag); the snapshot arrives
  // at tick 5 and B goes Live in generation 1; B
  // runs to tick 12 and stops, and the held poll
  // returns B's tick-12 503 as the sole ending
  // report. The guard rejected tick 12 for exceeding
  // both B's independent estimate (5) and its
  // starting reference (10), leaving B Live. No
  // unconfirmed earlier room awaits this report —
  // A is confirmed — so by elimination the held
  // poll is B's own evidence and ends B at 12.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10)); // A confirmed at 10
    const b = r.world(); // B's snapshot issued
    const held = r.issue('B-held'); // poll issued while B pending
    await b.answer(5); // B recovers Live, generation 1
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    await held.answer(s503(12)); // B stopped at 12: sole report
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 12);
  }

  // Sol r35 elimination variant: an unconfirmed
  // earlier room exists, but its span cannot reach
  // the report's tick, so it is not a competing
  // correction interpretation. Synthetic episode:
  // C ends unconfirmed at tick 9; D ends confirmed
  // at tick 6; E starts at tick 2 and a held poll
  // requested after E's snapshot returns a tick-8
  // 503. Tick 8 is below C's final tick, so it
  // cannot be C's corrected final, and D is
  // confirmed: no competitor exists, and the 503
  // ends E at tick 8. Pre-fix the span guard
  // excluded it (8 above E's independent final 2
  // and starting reference 6) and E stayed Live.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 5, gen: 0},
          {seq: 20, tick: 3, gen: 1},
          {seq: 24, tick: 2, gen: 2}],
        stops: [{seq: 12, tick: 9, gen: 0},
          {seq: 22, tick: 6, is503: true, gen: 1, receiptSeq: 22},
          {seq: 26, tick: 8, is503: true, gen: 2, receiptSeq: 26}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.liveStart, null); // E ended, not Live
    assert.equal(out.R, 8); // at the held poll's tick
    assert.equal(out.roomStart, 24); // E is the ended room
  }

  // Sol r36 defect: a continuation snapshot
  // bypasses the competitor exclusion. Same
  // synthetic chain as the r35 elimination
  // variant, but the held poll returns tick 12
  // and E has a continuation snapshot at tick
  // 3 (request 28). C ends unconfirmed at tick
  // 9, so C is an eligible correction
  // competitor for the tick-12 report: its
  // boundary precedes poll 26, tick 12 reaches
  // C's final tick, and tick 12 exceeds the
  // next candidate's tick 3. The end search
  // excludes the report from ending E, but
  // pre-fix advanceBefore's live-room branch
  // replayed it when the continuation was
  // processed, ended E at tick 12, and turned
  // snapshot 28 into a separate candidate.
  // Post-fix the report confirms C as its
  // corrected final and snapshot 28 continues
  // E. The delivery variant delivers the
  // continuation body (receipt 27) before the
  // poll's receipt (29): exclusion follows
  // request order, so E continues either way.
  for (const delivered of [false, true]) {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 5, gen: 0},
          {seq: 20, tick: 3, gen: 1},
          {seq: 24, tick: 2, gen: 2},
          {seq: 28, tick: 3, gen: 3${delivered ? ', receiptSeq: 27' : ''}}],
        stops: [{seq: 12, tick: 9, gen: 0},
          {seq: 22, tick: 6, is503: true, gen: 1, receiptSeq: 22},
          {seq: 26, tick: 12, is503: true, gen: 2, receiptSeq: ${delivered ? 29 : 26}}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        latestSeq: o.live ? o.live.latestSeq : null,
        latestTick: o.live ? o.live.latestTick : null,
        confirmSeq: o.live ? o.live.confirmSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.liveStart, 24, `delivered=${delivered}`); // E continues
    assert.equal(out.latestSeq, 28, `delivered=${delivered}`);
    assert.equal(out.latestTick, 3, `delivered=${delivered}`);
    assert.equal(out.confirmSeq, 22, `delivered=${delivered}`); // D's own receipt
    assert.equal(out.R, 6, `delivered=${delivered}`); // chain end still D
    assert.equal(out.roomStart, 20, `delivered=${delivered}`);
  }

  // Sol r36 predecessor-competitor variant: D
  // ends by plain termination, so the live
  // room's predecessor itself is the unconfirmed
  // competitor awaiting the tick-12 report as
  // its corrected final. The report confirms D
  // at its receipt (26) and E continues on its
  // continuation snapshot. Pre-fix
  // advanceBefore ended E at tick 12.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 5, gen: 0},
          {seq: 20, tick: 3, gen: 1},
          {seq: 24, tick: 2, gen: 2},
          {seq: 28, tick: 3, gen: 3}],
        stops: [{seq: 12, tick: 9, gen: 0},
          {seq: 22, tick: 6, gen: 1},
          {seq: 26, tick: 12, is503: true, gen: 2, receiptSeq: 26}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        latestSeq: o.live ? o.live.latestSeq : null,
        confirmSeq: o.live ? o.live.confirmSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.liveStart, 24); // E continues
    assert.equal(out.latestSeq, 28);
    assert.equal(out.confirmSeq, 26); // correction confirms D
    assert.equal(out.R, 6);
    assert.equal(out.roomStart, 20);
  }

  // Sol r36 regression-candidate variant: the
  // candidate after E regresses (tick 1)
  // instead of continuing it. advanceBefore
  // still replays poll 26 against the live
  // room first; the exclusion keeps E from
  // ending at tick 12, so E regresses at its
  // latest tick 2 and the tick-1 candidate
  // starts the next room unconfirmed. Pre-fix
  // E ended at 12 and confirmed the next room
  // at receipt 26.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 5, gen: 0},
          {seq: 20, tick: 3, gen: 1},
          {seq: 24, tick: 2, gen: 2},
          {seq: 30, tick: 1, gen: 3}],
        stops: [{seq: 12, tick: 9, gen: 0},
          {seq: 22, tick: 6, is503: true, gen: 1, receiptSeq: 22},
          {seq: 26, tick: 12, is503: true, gen: 2, receiptSeq: 26}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        confirmSeq: o.live ? o.live.confirmSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.liveStart, 30); // next room starts
    assert.equal(out.R, 2); // E regressed at its latest tick
    assert.equal(out.roomStart, 24);
    assert.equal(out.confirmSeq, Infinity); // E unconfirmed
  }

  // Sol r36 elimination control: with no
  // competitor (tick 8 below C's final tick),
  // the held poll still ends E through
  // advanceBefore when the continuation is
  // processed, and snapshot 28 starts the next
  // room. The exclusion must not suppress a
  // genuine held poll on the continuation
  // path.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 5, gen: 0},
          {seq: 20, tick: 3, gen: 1},
          {seq: 24, tick: 2, gen: 2},
          {seq: 28, tick: 3, gen: 3}],
        stops: [{seq: 12, tick: 9, gen: 0},
          {seq: 22, tick: 6, is503: true, gen: 1, receiptSeq: 22},
          {seq: 26, tick: 8, is503: true, gen: 2, receiptSeq: 26}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.R, 8); // E ended at the held poll's tick
    assert.equal(out.roomStart, 24);
    assert.equal(out.liveStart, 28); // snapshot 28 is the next room
  }

  // Sol r36 later-generation variant: a ticked
  // report issued in a later generation than
  // the live room's is a later room's report
  // (end-search rule) and must not end the
  // live room through advanceBefore or the
  // sweep either. Pre-fix both paths ended E
  // at tick 12.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 5, gen: 0},
          {seq: 20, tick: 3, gen: 1},
          {seq: 24, tick: 2, gen: 2},
          {seq: 28, tick: 3, gen: 3}],
        stops: [{seq: 12, tick: 9, gen: 0},
          {seq: 22, tick: 6, is503: true, gen: 1, receiptSeq: 22},
          {seq: 26, tick: 12, is503: true, gen: 4, receiptSeq: 26}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        latestSeq: o.live ? o.live.latestSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.liveStart, 24); // E continues
    assert.equal(out.latestSeq, 28);
    assert.equal(out.R, 6);
    assert.equal(out.roomStart, 20);
  }

  // Fix41 residual (d): tickless-spend ordering
  // in confirmFor. The r36 chain plus a tickless
  // 503 (request 32, receipt 32): confirmFor
  // spent the tickless receipt on competitor C
  // during D's end, before the ticked correction
  // (receipt 26) was attributed, so C vanished
  // as a competitor and the ticked report ended
  // E at tick 12 by elimination. Receipt order
  // governs: the ticked correction delivered
  // first confirms C at receipt 26, leaving the
  // tickless receipt to end E at its latest
  // tick 3 — the next candidate then recovers
  // at E's tickless confirmation receipt 32.
  // Pre-fix E ended at 12 and the next room
  // recovered unconfirmed.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 5, gen: 0},
          {seq: 20, tick: 3, gen: 1},
          {seq: 24, tick: 2, gen: 2},
          {seq: 28, tick: 3, gen: 3},
          {seq: 36, tick: 1, gen: 4}],
        stops: [{seq: 12, tick: 9, gen: 0},
          {seq: 22, tick: 6, is503: true, gen: 1, receiptSeq: 22},
          {seq: 26, tick: 12, is503: true, gen: 2, receiptSeq: 26},
          {seq: 32, tick: null, is503: true, gen: 3, receiptSeq: 32}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        confirmSeq: o.live ? o.live.confirmSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.R, 3); // E ended at its latest tick, not 12
    assert.equal(out.roomStart, 24); // E is the ended room
    assert.equal(out.liveStart, 36); // next candidate recovers
    assert.equal(out.confirmSeq, 32); // at E's tickless receipt
  }

  // Fix41 residual (d), two corrections: a
  // second ticked correction (tick 13, receipt
  // 30) delivered before the tickless receipt
  // also confirms C, raising its final tick;
  // neither correction ends E. Pre-fix the
  // tickless spend on C left both corrections
  // to end later rooms at ticks 12 and 13.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 5, gen: 0},
          {seq: 20, tick: 3, gen: 1},
          {seq: 24, tick: 2, gen: 2},
          {seq: 28, tick: 3, gen: 3}],
        stops: [{seq: 12, tick: 9, gen: 0},
          {seq: 22, tick: 6, is503: true, gen: 1, receiptSeq: 22},
          {seq: 26, tick: 12, is503: true, gen: 2, receiptSeq: 26},
          {seq: 30, tick: 13, is503: true, gen: 2, receiptSeq: 30},
          {seq: 32, tick: null, is503: true, gen: 3, receiptSeq: 32}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.liveStart, null); // E ended, not Live
    assert.equal(out.R, 3); // at its latest tick via the tickless
    assert.equal(out.roomStart, 24);
  }

  // Fix41 residual (d), bind path: the same
  // receipt-order preemption at
  // bindTicklessReceipt. D ends by plain
  // termination as an implied room, so C
  // reaches earlierUnconfirmed without a
  // confirmFor spend; the tickless receipt
  // (request 32) would spend on C through the
  // bind, but the ticked correction (request
  // 34, receipt 30) was delivered first and
  // confirms C, so receipt 32 confirms D and
  // the second tickless receipt (38) ends E
  // at its latest tick 3. Pre-fix the bind
  // spent receipt 32 on C and the correction
  // ended E at tick 12 by elimination.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 5, gen: 0},
          {seq: 20, tick: 3, gen: 1},
          {seq: 24, tick: 2, gen: 2},
          {seq: 28, tick: 3, gen: 3},
          {seq: 36, tick: 1, gen: 4}],
        stops: [{seq: 12, tick: 9, gen: 0},
          {seq: 22, tick: 6, gen: 1},
          {seq: 32, tick: null, is503: true, gen: 3, receiptSeq: 32},
          {seq: 34, tick: 12, is503: true, gen: 2, receiptSeq: 30},
          {seq: 38, tick: null, is503: true, gen: 3, receiptSeq: 38}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        confirmSeq: o.live ? o.live.confirmSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.R, 3); // E ended at its latest tick, not 12
    assert.equal(out.roomStart, 24);
    assert.equal(out.liveStart, 36); // next candidate recovers
    assert.equal(out.confirmSeq, 38); // at E's second tickless receipt
  }

  // Fix41 residual (d) control, tickless only:
  // with no ticked correction, the tickless
  // receipt still spends predecessor-first on
  // C during D's end, and E continues Live on
  // its continuation snapshot.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 5, gen: 0},
          {seq: 20, tick: 3, gen: 1},
          {seq: 24, tick: 2, gen: 2},
          {seq: 28, tick: 3, gen: 3}],
        stops: [{seq: 12, tick: 9, gen: 0},
          {seq: 22, tick: 6, is503: true, gen: 1, receiptSeq: 22},
          {seq: 32, tick: null, is503: true, gen: 3, receiptSeq: 32}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        latestSeq: o.live ? o.live.latestSeq : null,
        confirmSeq: o.live ? o.live.confirmSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.liveStart, 24); // E continues
    assert.equal(out.latestSeq, 28);
    assert.equal(out.confirmSeq, 22); // D's own receipt
    assert.equal(out.R, 6); // chain end still D
    assert.equal(out.roomStart, 20);
  }

  // Fix41 residual (d) control, ticked
  // correction delivered after the tickless
  // receipt (receipt 40 vs 32): the tickless
  // receipt was the first confirmation
  // delivered and spends on C first, so the
  // ticked report then ends E at tick 12 by
  // elimination and snapshot 28 recovers at
  // its receipt 40. Receipt order, not request
  // order, decides which confirmation lands
  // first.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 5, gen: 0},
          {seq: 20, tick: 3, gen: 1},
          {seq: 24, tick: 2, gen: 2},
          {seq: 28, tick: 3, gen: 3}],
        stops: [{seq: 12, tick: 9, gen: 0},
          {seq: 22, tick: 6, is503: true, gen: 1, receiptSeq: 22},
          {seq: 26, tick: 12, is503: true, gen: 2, receiptSeq: 40},
          {seq: 32, tick: null, is503: true, gen: 3, receiptSeq: 32}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        confirmSeq: o.live ? o.live.confirmSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.R, 12); // E ended at the ticked report's tick
    assert.equal(out.roomStart, 24);
    assert.equal(out.liveStart, 28); // snapshot 28 is the next room
    assert.equal(out.confirmSeq, 40); // recovered at the ticked receipt
  }

  // Sol r37 defect: an earlier room consumes a
  // later room's own ticked 503. The r36 chain
  // with D confirmed at receipt 23 and E
  // starting at request 24 in generation 3:
  // E's own generation-3 poll (request 29)
  // reports E's final tick 12 at receipt 31,
  // and a tickless 503 (request 30) arrives at
  // receipt 33. E ends at tick 12 with 503:29
  // in its stop set, and the next candidate
  // recovers at receipt 31. Pre-fix,
  // tickedCorrectionsBefore consumed E's poll
  // as C's corrected final during D's
  // confirmFor — it checked receipt order,
  // boundary, tick, and cNext but not
  // generation or room ownership — so E ended
  // at tick 2 with 503:30 as its ending
  // evidence.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 5, gen: 0},
          {seq: 20, tick: 3, gen: 1},
          {seq: 24, tick: 2, gen: 2},
          {seq: 36, tick: 1, gen: 4}],
        stops: [{seq: 12, tick: 9, gen: 0},
          {seq: 22, tick: 6, is503: true, gen: 1, receiptSeq: 23},
          {seq: 29, tick: 12, is503: true, gen: 3, receiptSeq: 31},
          {seq: 30, tick: null, is503: true, gen: 3, receiptSeq: 33}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        confirmSeq: o.live ? o.live.confirmSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.R, 12); // E ended at its reported final tick
    assert.equal(out.roomStart, 24); // E is the ended room
    assert.equal(out.liveStart, 36); // next candidate recovers
    assert.equal(out.confirmSeq, 31); // at E's own ticked receipt
  }

  // Sol r37 defect, bind path: the same
  // ownership check at bindTicklessReceipt.
  // D ends by plain termination, so the
  // tickless receipt spends through the bind;
  // pre-fix the bind consumed E's
  // generation-3 poll as D's corrected final
  // and the tickless receipt ended E at
  // tick 2. Post-fix the tickless receipt
  // confirms D and E ends at tick 12 on its
  // own poll.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 5, gen: 0},
          {seq: 20, tick: 3, gen: 1},
          {seq: 24, tick: 2, gen: 2},
          {seq: 36, tick: 1, gen: 4}],
        stops: [{seq: 12, tick: 9, gen: 0},
          {seq: 22, tick: 6, gen: 1},
          {seq: 29, tick: 12, is503: true, gen: 3, receiptSeq: 31},
          {seq: 30, tick: null, is503: true, gen: 3, receiptSeq: 33}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        confirmSeq: o.live ? o.live.confirmSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.R, 12); // E ended at its reported final tick
    assert.equal(out.roomStart, 24);
    assert.equal(out.liveStart, 36); // next candidate recovers
    assert.equal(out.confirmSeq, 31); // at E's own ticked receipt
  }

  // Sol r37 control, earlier-generation
  // correction still preempts: the same
  // request-29 poll issued in generation 2
  // (before E recovered) is C's corrected
  // final exactly as in r36 — it confirms C
  // before the tickless receipt may spend,
  // and E ends at its latest tick 3. The
  // ownership check must not suppress a
  // genuine earlier-generation correction
  // merely for being requested after E's
  // snapshot.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 5, gen: 0},
          {seq: 20, tick: 3, gen: 1},
          {seq: 24, tick: 2, gen: 2},
          {seq: 28, tick: 3, gen: 3},
          {seq: 36, tick: 1, gen: 4}],
        stops: [{seq: 12, tick: 9, gen: 0},
          {seq: 22, tick: 6, is503: true, gen: 1, receiptSeq: 23},
          {seq: 29, tick: 12, is503: true, gen: 2, receiptSeq: 31},
          {seq: 30, tick: null, is503: true, gen: 3, receiptSeq: 33}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        confirmSeq: o.live ? o.live.confirmSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.R, 3); // E ended at its latest tick, not 12
    assert.equal(out.roomStart, 24);
    assert.equal(out.liveStart, 36); // next candidate recovers
    assert.equal(out.confirmSeq, 33); // at E's tickless receipt
  }

  // Sol r37 variant, correction in C's own
  // generation requested before E's first
  // snapshot: a generation-1 poll (request
  // 23) reporting tick 12 is attributed by
  // advanceBefore to C — issued in an earlier
  // generation than the chain-end room D's,
  // while C is still unconfirmed — so it
  // confirms C before the tickless receipt
  // spends, and E ends at its latest tick 3.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 5, gen: 0},
          {seq: 20, tick: 3, gen: 1},
          {seq: 24, tick: 2, gen: 2},
          {seq: 28, tick: 3, gen: 3},
          {seq: 36, tick: 1, gen: 4}],
        stops: [{seq: 12, tick: 9, gen: 0},
          {seq: 22, tick: 6, is503: true, gen: 1, receiptSeq: 22},
          {seq: 23, tick: 12, is503: true, gen: 1, receiptSeq: 25},
          {seq: 30, tick: null, is503: true, gen: 3, receiptSeq: 33}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        confirmSeq: o.live ? o.live.confirmSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.R, 3); // E ended at its latest tick, not 12
    assert.equal(out.roomStart, 24);
    assert.equal(out.liveStart, 36); // next candidate recovers
    assert.equal(out.confirmSeq, 33); // at E's tickless receipt
  }

  // Sol r37 span variant: D ends by plain
  // termination at tick 13, above the tick-12
  // report, so the report is at or below the
  // reference E started under and ends E as
  // its held poll even in generation 2 —
  // advanceBefore attributes it to E, not to
  // C, whose competitor test it passes (tick
  // 12 reaches C's final 9 and exceeds the
  // next candidate's tick). Pre-fix the spend
  // consumed it as C's correction and E
  // regressed unconfirmed at tick 2.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 5, gen: 0},
          {seq: 20, tick: 3, gen: 1},
          {seq: 24, tick: 2, gen: 2},
          {seq: 36, tick: 1, gen: 4}],
        stops: [{seq: 12, tick: 9, gen: 0},
          {seq: 22, tick: 13, gen: 1},
          {seq: 29, tick: 12, is503: true, gen: 2, receiptSeq: 31},
          {seq: 30, tick: null, is503: true, gen: 3, receiptSeq: 33}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        confirmSeq: o.live ? o.live.confirmSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.R, 12); // E ended at the held poll's tick
    assert.equal(out.roomStart, 24);
    assert.equal(out.liveStart, 36); // next candidate recovers
    assert.equal(out.confirmSeq, 31); // at the held poll's receipt
  }

  // Sol r38 defect: correction ownership treats
  // the latest snapshot as a room start. The
  // r37 confirmFor chain with E's continuation
  // {seq 28, tick 3, gen 3} between E's first
  // snapshot (request 24) and its
  // generation-3 poll (request 29, final tick
  // 12 at receipt 31; tickless receipt 33):
  // the continuation is E's own snapshot, so
  // E keeps its generation-3 ownership and
  // request-24 start, and 503:29 ends E at
  // tick 12 confirming it at receipt 31.
  // Pre-fix the ownership check took request
  // 28 as a room start, computed generation 4,
  // and admitted the generation-3 poll as C's
  // correction, ending E at tick 3 with
  // 503:30.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 5, gen: 0},
          {seq: 20, tick: 3, gen: 1},
          {seq: 24, tick: 2, gen: 2},
          {seq: 28, tick: 3, gen: 3},
          {seq: 36, tick: 1, gen: 4}],
        stops: [{seq: 12, tick: 9, gen: 0},
          {seq: 22, tick: 6, is503: true, gen: 1, receiptSeq: 23},
          {seq: 29, tick: 12, is503: true, gen: 3, receiptSeq: 31},
          {seq: 30, tick: null, is503: true, gen: 3, receiptSeq: 33}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        confirmSeq: o.live ? o.live.confirmSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.R, 12); // E ended at its reported final tick
    assert.equal(out.roomStart, 24); // E is the ended room
    assert.equal(out.liveStart, 36); // next candidate recovers
    assert.equal(out.confirmSeq, 31); // at E's own ticked receipt
  }

  // Sol r38 defect, bind path: the same
  // continuation at bindTicklessReceipt. D
  // ends by plain termination, so the tickless
  // receipt spends through the bind; pre-fix
  // the bind consumed E's generation-3 poll
  // as D's corrected final under the inflated
  // generation and E regressed unconfirmed.
  // Post-fix the tickless receipt confirms D
  // and E ends at tick 12 on its own poll.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 5, gen: 0},
          {seq: 20, tick: 3, gen: 1},
          {seq: 24, tick: 2, gen: 2},
          {seq: 28, tick: 3, gen: 3},
          {seq: 36, tick: 1, gen: 4}],
        stops: [{seq: 12, tick: 9, gen: 0},
          {seq: 22, tick: 6, gen: 1},
          {seq: 29, tick: 12, is503: true, gen: 3, receiptSeq: 31},
          {seq: 30, tick: null, is503: true, gen: 3, receiptSeq: 33}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        confirmSeq: o.live ? o.live.confirmSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.R, 12); // E ended at its reported final tick
    assert.equal(out.roomStart, 24);
    assert.equal(out.liveStart, 36); // next candidate recovers
    assert.equal(out.confirmSeq, 31); // at E's own ticked receipt
  }

  // Sol r38 span variant: the r37 span chain
  // with E's continuation added. D ends by
  // plain termination at tick 13, so E starts
  // under reference 13 and its generation-2
  // tick-12 poll is held ending evidence at
  // or below that start reference. Pre-fix
  // the spend check simulated the reference
  // before request 28, got E's latest tick 3,
  // and let C consume the poll, ending E at
  // tick 3 with snap:24 and leaving the
  // successor unconfirmed. Post-fix the span
  // test uses E's true start reference 13.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 5, gen: 0},
          {seq: 20, tick: 3, gen: 1},
          {seq: 24, tick: 2, gen: 2},
          {seq: 28, tick: 3, gen: 3},
          {seq: 36, tick: 1, gen: 4}],
        stops: [{seq: 12, tick: 9, gen: 0},
          {seq: 22, tick: 13, gen: 1},
          {seq: 29, tick: 12, is503: true, gen: 2, receiptSeq: 31},
          {seq: 30, tick: null, is503: true, gen: 3, receiptSeq: 33}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        confirmSeq: o.live ? o.live.confirmSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.R, 12); // E ended at the held poll's tick
    assert.equal(out.roomStart, 24);
    assert.equal(out.liveStart, 36); // next candidate recovers
    assert.equal(out.confirmSeq, 31); // at the held poll's receipt
  }

  // Sol r38 untagged control: the blocker
  // chain with no generation tag on the
  // tick-12 poll. An untagged report carries
  // no generation evidence, so it is judged
  // by the competitor and span tests alone —
  // C still awaits it as a corrected final
  // (tick 12 reaches C's final 9, above E's
  // start reference 6) — exactly as the live
  // span guard requires defined generations
  // before applying its exclusion. It
  // confirms C before the tickless receipt
  // spends, and E ends at its latest tick 3.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 5, gen: 0},
          {seq: 20, tick: 3, gen: 1},
          {seq: 24, tick: 2, gen: 2},
          {seq: 28, tick: 3, gen: 3},
          {seq: 36, tick: 1, gen: 4}],
        stops: [{seq: 12, tick: 9, gen: 0},
          {seq: 22, tick: 6, is503: true, gen: 1, receiptSeq: 23},
          {seq: 29, tick: 12, is503: true, receiptSeq: 31},
          {seq: 30, tick: null, is503: true, gen: 3, receiptSeq: 33}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        confirmSeq: o.live ? o.live.confirmSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.R, 3); // E ended at its latest tick, not 12
    assert.equal(out.roomStart, 24);
    assert.equal(out.liveStart, 36); // next candidate recovers
    assert.equal(out.confirmSeq, 33); // at E's tickless receipt
  }

  // Sol r39 defect (residual h, tick-zero variant): a
  // tickless ending must defer past same-room
  // continuations exactly as a ticked ending does. B
  // recovers at tick 0; a second /world is issued
  // while B is still at tick 0; B's tickless 503 is
  // delivered before the second tick-0 body is
  // released. The held body is B's own snapshot, so
  // the page stays Ended with roles disabled and
  // the generation does not advance; only a fresh
  // post-confirmation snapshot recovers. Pre-fix
  // the tickless stop ended B at its first
  // snapshot, the held tick-0 body started a new
  // room (tick 0 qualifies even at reference 0),
  // and late-body recovery re-enabled controls at
  // generation 2.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(0); // B recovers at tick 0
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(r.roomElements));
    const genB = vm.runInContext('roomGeneration', r.ctx);
    const held = r.world(); // B's next snapshot, held
    await r.issue('B-status').answer(s503()); // tickless stop first
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await held.answer(0); // B's own tick-0 body: no resurrection
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('roomGeneration', r.ctx), genB);
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 0);
    await r.world().answer(0); // fresh snapshot recovers
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(r.roomElements));
    assert.equal(vm.runInContext('roomGeneration', r.ctx), genB + 1);
  }

  // Sol r39 defect, positive-tick variant: two
  // same-room continuations issued before B's
  // tickless receipt raise B's tickless reference
  // to 5; neither body may split into a successor
  // room. Pre-fix the tick-3 body started a room
  // below the raised reference and late-body
  // recovery re-enabled controls at tick 3.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.world().answer(2); // B recovers at tick 2
    assert.match(r.roomElements.status.textContent, /^Live/);
    const w3 = r.world(), w5 = r.world();
    await r.issue('B-status').answer(s503()); // tickless stop first
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await w3.answer(3); // B continuation: stays Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await w5.answer(5); // B continuation: B ends at tick 5
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext('endedLastTick', r.ctx), 5);
    await r.world().answer(0); // fresh snapshot recovers
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r39 control: a genuine successor tick-0
  // snapshot issued before the predecessor's
  // confirming poll was requested still recovers
  // when its body delivers after the receipt. The
  // predecessor ends at tick 5 on termination
  // evidence alone; the tick-0 body regresses
  // below that final tick, so it is the successor
  // room's snapshot, never a continuation.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    await r.issue('B-term').answer(term(5)); // B ends at 5, unconfirmed
    const succ = r.world(); // successor snapshot issued first
    await r.issue('B-confirm').answer(s503()); // then B's confirmation
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    await succ.answer(0); // body after receipt: successor recovers
    assert.equal(r.roomElements.status.textContent,
      'Waiting · Watching the room at tick 0.');
    assert.ok(rolesEnabled(r.roomElements));
  }

  // Sol r39 defect, synthetic end-search deferral:
  // B starts at tick 0 (request 10), its tick-0
  // continuation is request 14, B's tickless 503
  // is request 16 delivered at 17, and the
  // successor snapshot is request 18. The
  // continuation stays with B, so the successor
  // starts at 18 confirming at 17. Pre-fix B
  // ended at its first snapshot and request 14
  // started the successor room.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 0, gen: 0},
          {seq: 14, tick: 0, gen: 1},
          {seq: 18, tick: 0, gen: 1}],
        stops: [{seq: 16, tick: null, is503: true, gen: 1, receiptSeq: 17}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        confirmSeq: o.live ? o.live.confirmSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.R, 0); // B ended at tick 0
    assert.equal(out.roomStart, 10); // B is the ended room
    assert.equal(out.liveStart, 18); // successor starts at 18
    assert.equal(out.confirmSeq, 17); // at B's tickless receipt
  }

  // Sol r39 defect, synthetic advanceBefore path:
  // B is left live by a ticked deferral (tick-9
  // termination at request 16, tick-0 continuation
  // at 14); B's tickless 503 (request 12,
  // delivered 15) then ends B in advanceBefore
  // when the continuation replays. The
  // continuation was issued before that receipt,
  // so it stays with B and the successor starts
  // at 18 under B's corrected final tick 9.
  // Pre-fix the continuation started a new room
  // that the tick-9 report then ended, leaving
  // no live successor.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 10, startSeq: 2, baseConfirm503Seq: 2,
        confirmed503AtStart: true, baseGen: 0,
        candidates: [{seq: 10, tick: 0, gen: 0},
          {seq: 14, tick: 0, gen: 1},
          {seq: 18, tick: 0, gen: 1}],
        stops: [{seq: 12, tick: null, is503: true, gen: 1, receiptSeq: 15},
          {seq: 16, tick: 9, gen: 1, receiptSeq: 17}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        confirmSeq: o.live ? o.live.confirmSeq : null,
        R: o.R, roomStart: o.RRoomStart};
    })()`, r.ctx);
    assert.equal(out.R, 9); // B's corrected final tick
    assert.equal(out.roomStart, 10); // B is the ended room
    assert.equal(out.liveStart, 18); // successor starts at 18
    assert.equal(out.confirmSeq, 15); // at B's tickless receipt
  }

  // Sol r39 defect, synthetic pre-latch guard: a
  // tick-0 snapshot issued before the latch
  // (request 10, latch at 20) against a base
  // room that ended at tick 0 is the base room's
  // own snapshot, never a successor candidate;
  // the successor starts at the post-latch
  // snapshot (request 30). Pre-fix request 10
  // started the successor room.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const ep = {baseRef: 0, startSeq: 20, baseConfirm503Seq: Infinity,
        confirmed503AtStart: false, baseGen: 0,
        candidates: [{seq: 10, tick: 0, receiptSeq: 30},
          {seq: 30, tick: 0, receiptSeq: 31}],
        stops: [{seq: 22, tick: null, is503: true, receiptSeq: 25}],
        lossByRoom: new Map()};
      const o = adjudicate(ep);
      return {liveStart: o.live ? o.live.startSeq : null,
        confirmSeq: o.live ? o.live.confirmSeq : null,
        R: o.R};
    })()`, r.ctx);
    assert.equal(out.R, 0);
    assert.equal(out.liveStart, 30); // successor starts post-latch
    assert.equal(out.confirmSeq, 25);
  }

  // Sol r30 defect 2: a late first snapshot must not
  // invalidate an in-flight poll for the same recovered
  // room. Snapshots at ticks 3 and 5 are issued in that
  // order; tick 5 is delivered first and recovers, a
  // poll is issued for the recovered room, then the
  // tick-3 body arrives and moves the room's start back
  // to the earlier snapshot. The room is the same room,
  // so the poll's connection failure still latches
  // Ended. Pre-fix replay bumped the room generation on
  // the start revision and the loss gate dropped the
  // poll as an older room's, leaving the page Live.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const w3 = r.world(), w5 = r.world();
    await w5.answer(5); // later snapshot delivered first: recovers
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    const poll = r.issue('room-poll'); // issued for the recovered room
    await w3.answer(3); // late first snapshot: start moves back
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    assert.equal(vm.runInContext('lastLiveTick', r.ctx), 5);
    await poll.lose(); // same-room failure latches Ended
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
  }

  // Sol r30 defect 3: a stale snapshot body must not
  // lower the room's last live tick. After the tick-5
  // and tick-3 bodies settle (same order as defect 2), a
  // new poll fails: the loss records tick 5, the room's
  // latest tick, and a fresh tick-4 snapshot is then a
  // replacement room, not a same-room continuation.
  // Pre-fix the late tick-3 body overwrote lastLiveTick
  // even though replay retained tick 5, the loss
  // recorded tick 3, and tick 4 took the continuation
  // path, preserving the old room identity.
  {
    const r = await probeRoom();
    await r.issue('A-end').answer(s503(10));
    const w3 = r.world(), w5 = r.world();
    await w5.answer(5);
    assert.match(r.roomElements.status.textContent, /^Live/);
    await w3.answer(3); // stale body: tick stays 5
    assert.equal(vm.runInContext('lastLiveTick', r.ctx), 5);
    const oldStart = vm.runInContext('recovery.seq', r.ctx);
    await r.issue('room-poll').lose(); // loss records tick 5
    assert.match(r.roomElements.status.textContent, /^Ended/);
    assert.ok(rolesDisabled(r.roomElements));
    assert.equal(vm.runInContext(
      'episode.stops.find(s => s.loss).tick', r.ctx), 5);
    const w4 = r.world();
    const w4Seq = vm.runInContext('requestSeq', r.ctx);
    await w4.answer(4); // replacement room, not continuation
    assert.match(r.roomElements.status.textContent, /^Live/);
    assert.ok(rolesEnabled(r.roomElements));
    assert.equal(vm.runInContext('recovery.seq', r.ctx), w4Seq);
    assert.notEqual(vm.runInContext('recovery.seq', r.ctx), oldStart);
    assert.equal(vm.runInContext('lastLiveTick', r.ctx), 4);
  }

  // Sol r24 helper-level gap (loss-only rival overlap): an
  // orphan loss record captured against the unsplit room
  // carries {term:6, loss:11}; the predecessor room holds
  // {term:6} and the ending room finishes with
  // {term:9, loss:11} — its own loss stop joins as a repeat
  // report. The ending room's rival set must include that
  // loss-join token: with only {term:9} as rival, the orphan
  // intersected the predecessor alone and confirmed it,
  // freeing the tickless receipt to confirm the ending room
  // on ambiguous evidence. Post-fix the orphan confirms
  // neither room, the tickless receipt binds
  // predecessor-first, and the ending room waits for its own
  // fresh loss. No UI sequence is known to create this
  // orphan record (the loss stop belongs to the ending
  // room, so a live capture keys it to that room), so the
  // regression drives adjudicate directly on the synthetic
  // episode Sol probed.
  {
    const r = await probeRoom();
    const out = vm.runInContext(`(() => {
      const termS = (seq, tick) => ({seq, tick});
      const rec = stopSet => ({stopSet: new Set(stopSet),
        bodyCounter: -1, contradictedSeq: 0});
      const ep = {baseRef: 10, startSeq: 4, baseConfirm503Seq: 4,
        confirmed503AtStart: true,
        candidates: [{seq: 8, tick: 3}, {seq: 12, tick: 2}],
        stops: [termS(6, 6), termS(9, 4),
          {seq: 10, tick: null, is503: true, receiptSeq: 10},
          {seq: 11, tick: 4, loss: true, roomStart: 8}],
        lossByRoom: new Map([['i:7', rec(['term:6', 'loss:11'])]])};
      const o = adjudicate(ep);
      const orphanConfirms = +lossConfirmsRoom(ep, o.RKey, o.RStopSet, 999,
          [{key: o.RPredKey, set: o.RPredStopSet}])
        + +lossConfirmsRoom(ep, o.RPredKey, o.RPredStopSet, 999,
          [{key: o.RKey, set: o.RStopSet}]);
      // The ending room's own fresh loss confirms it by
      // identity; the orphan still confirms neither.
      ep.lossByRoom.set(o.RKey, rec([...o.RStopSet]));
      const freshConfirms = lossConfirmsRoom(ep, o.RKey, o.RStopSet, 999,
        [{key: o.RPredKey, set: o.RPredStopSet}]);
      return {key: o.RKey, predKey: o.RPredKey,
        stopSet: [...o.RStopSet], predSet: [...o.RPredStopSet],
        confirmSeq: o.live ? o.live.confirmSeq : null,
        orphanConfirms, freshConfirms};
    })()`, r.ctx);
    assert.equal(out.key, 'c:8');
    assert.deepEqual([...out.stopSet].sort(), ['loss:11', 'term:9']);
    assert.deepEqual([...out.predSet], ['term:6']);
    assert.equal(out.orphanConfirms, 0); // spanning record confirms neither
    assert.equal(out.confirmSeq, Infinity); // tickless spent predecessor-first
    assert.equal(out.freshConfirms, true); // ending room's own loss confirms it
  }
}

(async () => {
  const html = await (await fetch(base)).text();
  for(const anchor of ['<button id="car">','<output id="status"','<div id="keys">','function draw(','async function tick(']){
    assert.ok(html.includes(anchor), 'Missing replay anchor: '+anchor);
  }
  assert.match(html,/<output id="status" aria-live="polite">/);
  const script = html.split('<script>')[1].split('</script>')[0];
  await assertGeneratedPlayback();
  await assertEndedStates(script);
  await assertFreshRoomRecovery(script);
  await assertLatchRaces(script);
  vm.runInContext(script, context);
  assert.match(html,/<button id="leave" aria-describedby="seat-release-help" disabled>Leave seat<\/button>/);
  assert.match(html,/<p id="seat-release-help">Once tick 1 has run in a strict trial, leaving your seat or switching roles interrupts the trial\. An interrupted trial is ineligible for comparison\.<\/p>/);
  for(const role of ['car','walker']){
    assert.equal(elements[role].attributes['aria-describedby'],'seat-release-help');
  }
  assert.equal(polling.ms, 50);
  assert.equal(key('keydown', 'Up').prevented, undefined); // spectator has no key grab
  assert.equal(elements.leave.disabled, true);
  assert.equal(elements.role.textContent, 'Role: Spectator');

  if(mode==='paired'||mode==='paired-strict'){
    if(mode==='paired-strict')assert.ok(terminationPath,'Pass the strict room termination path');
    const submitted=elements['submitted-target'], acknowledged=elements['acknowledged-target'];
    const readyCalls=()=>calls.filter(c=>c.path==='/ready');
    const enterStaging=async role=>{
      await elements[role].onclick();
      await pollUntil(()=>!elements.ready.hidden&&!elements.ready.disabled);
      assert.match(elements.status.textContent,/^Waiting/);
      assert.equal(submitted.textContent,'Staged submission: none');
      assert.equal(acknowledged.textContent,'Staging acknowledgment: none');
    };
    const stageMovement=async (direction,input,action)=>{
      const pose=lastObservation.ego, count=readyCalls().length;
      key('keydown',direction);
      assert.match(elements['current-input'].textContent,input);
      await assertStagingHolds(pose);
      assert.equal(readyCalls().length,count);
      const pending=elements.ready.onclick();
      assert.equal(submitted.textContent,'Staged submission: tick 1');
      assert.equal(acknowledged.textContent,'Staging acknowledgment: none');
      await pending;
      assert.deepEqual(readyCalls().slice(count).map(c=>c.body),[{action}]);
      assert.ok(readyCalls().at(-1).auth);
      assert.match(elements['trial-feedback'].textContent,/First action received/);
      assert.match(elements.status.textContent,/^Ready/);
      assert.equal(acknowledged.textContent,'Staging acknowledgment: tick 1');
      await assertStagingHolds(pose);
      assert.equal(acknowledged.textContent,'Staging acknowledgment: tick 1');
    };

    const stagingCar=await joinPeer('car');
    await enterStaging('walker');
    await stageMovement('Down',/walk down/,{dx:0,dy:1,speed:1.8});
    const stagingLeave=await fetch(base+'/leave',{method:'POST',
      headers:{Authorization:'Bearer '+stagingCar.token},body:'{}'});
    assert.equal(stagingLeave.status,200);
    await pollUntil(()=>acknowledged.textContent==='Staging acknowledgment: none');
    assert.equal(submitted.textContent,'Staged submission: none');
    assert.match(elements.status.textContent,/^Waiting/);
    assert.match(elements['trial-feedback'].textContent,/Car: waiting · Pedestrian: waiting/);
    await assertStagingHolds(lastObservation.ego);

    await enterStaging('car');
    const peer=await joinPeer('walker');
    const carAction={steer:0,throttle:1,brake:0};
    await stageMovement('Up',/accelerate/,carAction);
    assert.ok(calls.filter(c=>c.path==='/trial-status').every(c=>!c.auth));
    const start=await fetch(base+'/ready',{method:'POST',headers:{Authorization:'Bearer '+peer.token},
      body:JSON.stringify({action:{dx:0,dy:1,speed:1}})});
    assert.equal(start.status,200);
    assert.deepEqual(await nextCommand(),carAction);
    await pollUntil(()=>/^Last live queue acknowledgment: \d+$/.test(acknowledged.textContent));
    assert.equal(submitted.textContent,'Last live submission target: '+actions().at(-1).body.tick);
    assert.equal(elements.ready.hidden,true);
    assert.match(elements.status.textContent,/^Live/);
    const beforeLeave=actions().length;
    await elements.leave.onclick();
    assert.equal(calls.filter(c=>c.path==='/leave').at(-1).auth,readyCalls().at(-1).auth);
    assert.equal(elements.role.textContent,'Role: Spectator');
    assert.equal(elements.status.textContent,'Seat released. Trial outcome unconfirmed.');
    await polling.fn();
    if(mode==='paired-strict')
      assert.match(elements.status.textContent,/^(Ended · Room stopped\. Trial outcome unconfirmed\.|Connection lost — outcome unconfirmed)$/);
    else
      assert.equal(elements.status.textContent,'Seat released. Trial outcome unconfirmed.');
    assert.equal(actions().length,beforeLeave);
    if(mode==='paired-strict'){
      const termination=await readTermination();
      assert.equal(termination.stage,'started');
      assert.equal(termination.reason,'actor_left');
      assert.ok(termination.last_tick>=lastObservation.tick);
    }
    return;
  }

  await elements.car.onclick();
  assert.equal(elements.role.textContent, 'Role: Car');
  assert.equal(elements.car.attributes['aria-pressed'], 'true');
  assert.equal(elements.leave.disabled, false);
  assert.equal(key('keydown', 'Up').prevented, true);
  pointer('Right', 'down', 1);
  pointer('Right', 'down', 2);
  pointer('Right', 'up', 1); // does not cancel pointer 2
  assert.deepEqual(await nextCommand(), {steer: 1, throttle: 1, brake: 0});
  await pollUntil(()=>/\d$/.test(elements['acknowledged-target'].textContent));
  const acknowledged=elements['acknowledged-target'].textContent;
  rejectAction=true;
  await nextCommand();
  rejectAction=false;
  assert.equal(elements['submitted-target'].textContent,'Last live submission target: '+actions().at(-1).body.tick);
  assert.equal(elements['acknowledged-target'].textContent,acknowledged);
  assert.equal(slotPolling.ms, 1000);
  for(let tries=0; tries<5 && !elements.slots.textContent.includes('Car: active'); tries++){
    await slotPolling.fn();
    await sleep(15);
  }
  assert.match(elements.slots.textContent, /Car: active \(manual\).*Pedestrian: unclaimed/);
  assert.ok(calls.filter(call=>call.path==='/status').every(call=>call.method==='GET'&&!call.auth));
  const requestCount=calls.length;
  assert.equal(elements.mark.disabled, false);
  elements.mark.onclick();
  const marked=elements.marks.value;
  assert.match(marked, /^[1-9]\d*$/);
  elements.mark.onclick();
  assert.equal(elements.marks.value, marked);
  assert.match(elements['mark-feedback'].textContent, /already bookmarked/);
  await elements['copy-marks'].onclick();
  assert.equal(clipboardText, marked);
  failClipboard=true;
  await elements['copy-marks'].onclick();
  assert.equal(elements.marks.selected, true);
  assert.equal(key('keydown','Right',{target:elements.marks}).prevented, undefined);
  assert.equal(calls.length, requestCount); // bookmark and copy perform no HTTP
  assert.equal(capturePolling.ms,1200);
  const eligibility=(tick)=>({schema:1,snapshot_tick:tick,eligible_tick:tick,reason:'eligible'});
  const capturePath=()=>calls.filter(call=>call.path==='/capture-status');
  await sleep(30); // settle startup poll if the backend is not yet ready
  captureResponse={body:eligibility(12345)};
  await capturePolling.fn();
  assert.match(elements['capture-status'].textContent,/tick 12345/);
  assert.equal(elements['mark-confirmed'].disabled,false);
  const captureCount=calls.length;
  elements['mark-confirmed'].onclick();
  assert.deepEqual(elements.marks.value.split(','),[marked,'12345']);
  assert.equal(calls.length,captureCount);
  assert.ok(capturePath().every(call=>call.method==='GET'&&!call.auth));

  const ticketCalls=()=>calls.filter(call=>call.path==='/capture-ticket');
  assert.equal(ticketCalls().length,0); // no automatic request/download
  const validTicket={schema:'opg.capture-ticket.v1',recording_id:'a'.repeat(32),
                     tick:123456,frame_sha256:'b'.repeat(64)};
  ticketResponse={body:validTicket};
  await elements['save-ticket'].onclick();
  assert.equal(downloads.length,1);
  assert.equal(downloads[0].name,'capture-ticket-123456.json');
  assert.equal(downloads[0].blob.type,'application/json');
  assert.deepEqual(JSON.parse(await downloads[0].blob.text()),validTicket);
  assert.match(elements['ticket-feedback'].textContent,/tick 123456/);
  assert.deepEqual(ticketCalls().map(call=>[call.method,call.auth,call.cache]),[['GET',undefined,'no-store']]);
  for(const body of [{...validTicket,extra:'no'}, {...validTicket,tick:2**53},
                    {...validTicket,recording_id:'a'.repeat(31)+'\n'}]){
    ticketResponse={body};
    await elements['save-ticket'].onclick();
    assert.match(elements['ticket-feedback'].textContent,/nothing was saved/);
  }
  ticketResponse={status:409,body:{error:'awaiting_commands'}};
  await elements['save-ticket'].onclick();
  assert.match(elements['ticket-feedback'].textContent,/No eligible capture tick/);
  ticketResponse={body:validTicket};
  let finishTicket;
  suspendedTicket=new Promise(resolve=>{finishTicket=resolve;});
  const pendingTicket=elements['save-ticket'].onclick();
  document.hidden=true;
  documentEvents.get('visibilitychange')();
  document.hidden=false;
  documentEvents.get('visibilitychange')();
  finishTicket();
  await pendingTicket;
  suspendedTicket=null;
  assert.equal(downloads.length,1);
  assert.match(elements['ticket-feedback'].textContent,/canceled/);
  assert.equal(elements['save-ticket'].disabled,false);


  captureResponse={body:{...eligibility(12346),eligible_tick:12347}};
  await capturePolling.fn();
  assert.equal(elements['mark-confirmed'].disabled,true);
  assert.match(elements['capture-status'].textContent,/unavailable/);

  captureResponse={body:eligibility(12348)};
  await capturePolling.fn();
  clockOffset=1700;
  elements['mark-confirmed'].onclick();
  clockOffset=0;
  assert.equal(elements['mark-confirmed'].disabled,true);
  assert.match(elements['capture-status'].textContent,/expired/);
  assert.deepEqual(elements.marks.value.split(','),[marked,'12345']);

  key('keydown', 'Up'); // clipboard fallback focus clears input
  pointer('Right', 'down', 2);
  frozenObservation = lastObservation;
  const before = actions().length;
  await polling.fn();
  await polling.fn();
  assert.equal(actions().length, before); // no duplicate command for same target
  frozenObservation = {...lastObservation,tick:lastObservation.tick+1,observation_receipt:'bad-receipt'};
  await polling.fn();
  assert.equal(actions().length,before);
  assert.match(elements.status.textContent,/invalid observation receipt/);
  assert.doesNotMatch(elements.status.textContent,/bad-receipt/);
  frozenObservation = null;
  key('keydown', 'Down');
  assert.deepEqual(await nextCommand(), {steer: 1, throttle: 0, brake: 1});
  key('keyup', 'Down');
  pointer('Right', 'cancel', 2);
  assert.deepEqual(await nextCommand(), {steer: 0, throttle: 1, brake: 0});
  await pollUntil(()=>lastObservation.ego.speed>0);

  document.focused = false;
  events.get('blur')();
  assert.equal(elements['current-input'].textContent, 'Current input: brake, steer straight');
  assert.deepEqual(await nextCommand(), carStop);
  document.focused = true;
  key('keydown', 'Up', {repeat: true});
  assert.deepEqual(await nextCommand(), carStop);

  // Switch roles while an old-role observation is in flight.
  let started, release;
  const observationWaiting = new Promise(resolve => {started = resolve;});
  suspendedObservation = {started, release: new Promise(resolve => {release = resolve;})};
  const inFlight = polling.fn();
  await observationWaiting;
  const beforeSwitch = actions().length;
  await elements.walker.onclick();
  release();
  await inFlight;
  assert.equal(actions().length, beforeSwitch);
  assert.equal(elements.car.attributes['aria-pressed'], 'false');
  assert.equal(elements.walker.attributes['aria-pressed'], 'true');
  assert.equal(elements.role.textContent, 'Role: Pedestrian');
  const rolePosts = calls.filter(call => call.path === '/join' || call.path === '/leave');
  assert.deepEqual(rolePosts.map(call => [call.path, call.body.role]), [
    ['/join', 'car'], ['/leave', undefined], ['/join', 'walker'],
  ]);

  key('keydown', 'Right');
  pointer('Right', 'down', 3);
  pointer('Down', 'down', 4);
  key('keyup', 'Right'); // independent pointer still holds Right
  assert.deepEqual(await nextCommand(), {dx: 1, dy: 1, speed: 1.8});
  pointer('Right', 'lostpointercapture', 3);
  assert.deepEqual(await nextCommand(), {dx: 0, dy: 1, speed: 1.8});
  document.hidden = true;
  documentEvents.get('visibilitychange')();
  const beforeHide = calls.length;
  await polling.fn();
  assert.equal(calls.length, beforeHide);
  document.hidden = false;
  documentEvents.get('visibilitychange')();
  assert.deepEqual(await nextCommand(), walkerStop);

  key('keydown', 'Down');
  key('keydown', 'Right');
  assert.deepEqual(await nextCommand(), {dx: 1, dy: 1, speed: 1.8});
  key('keyup', 'Right');
  assert.equal(elements['current-input'].textContent, 'Current input: walk down at 1.8 m/s');
  assert.deepEqual(await nextCommand(), {dx: 0, dy: 1, speed: 1.8});
  key('keyup', 'Down');

  key('keydown', 'Left');
  assert.deepEqual(await nextCommand(), {dx: -1, dy: 0, speed: 1.8});
  events.get('pagehide')();
  assert.deepEqual(await nextCommand(), walkerStop);
  await sleep(160); // let accepted final commands reach the trace
  await elements.leave.onclick();
  const afterLeave = actions().length;
  await polling.fn();
  assert.equal(actions().length, afterLeave);
  assert.equal(elements.leave.disabled, true);
  assert.equal(key('keydown', 'Down').prevented, undefined);
  assert.equal(elements.status.textContent,'Seat released. Trial outcome unconfirmed.');
  assert.equal(elements.role.textContent,'Role: Spectator');

  await elements.car.onclick();
  await nextCommand();
  const disconnectedAuth=actions().at(-1).auth;
  key('keydown', 'Up');
  loseObservation=true;
  await polling.fn();
  assert.equal(elements.status.textContent,'Connection lost — outcome unconfirmed');
  assert.equal(elements.role.textContent,'Role: Car');
  assert.equal(key('keydown','Up').prevented,undefined);
  loseObservation=false;
  assert.deepEqual(await nextCommand(),carStop);
  assert.match(elements.status.textContent,/^Live/);
  const removed=await fetch(base+'/leave',{method:'POST',headers:{Authorization:disconnectedAuth},body:'{}'});
  assert.equal(removed.status,200);
  await polling.fn();
  assert.match(elements.status.textContent,/^Controller disconnected\. Trial outcome unconfirmed\./);
  assert.equal(elements.role.textContent,'Role: Spectator');
  assert.equal(elements['acknowledged-target'].textContent,'Last live queue acknowledgment: none');
  await elements.walker.onclick();
  assert.equal(elements.role.textContent,'Role: Pedestrian');
  assert.equal(elements['acknowledged-target'].textContent,'Last live queue acknowledgment: none');
  await nextCommand();
  assert.match(elements.status.textContent,/^Live/);
  assert.notEqual(actions().at(-1).auth,disconnectedAuth);
  await elements.leave.onclick();
  const seat=elements['seat-invite'];
  seat.value='a'.repeat(63)+'\n';
  const beforeInvalid=calls.length;
  await elements.car.onclick();
  assert.equal(calls.length,beforeInvalid);
  assert.equal(seat.value,'');
  seat.value='a'.repeat(64);
  assert.equal(key('keydown','Right',{target:seat}).prevented,undefined);
  const originalHost=context.location;
  context.location={protocol:'http:',hostname:'localhost'};
  await elements.car.onclick();
  assert.equal(calls.length,beforeInvalid);
  assert.equal(seat.value,'');
  context.location=originalHost;
  const exampleInvite='a'.repeat(64);
  seat.value=exampleInvite;
  await elements.car.onclick();
  assert.equal(seat.value,'');
  await polling.fn();
  await elements.leave.onclick();
  const credentialed=calls.filter(c=>c.invite);
  assert.deepEqual(credentialed.map(c=>[c.path,c.method,c.redirect,c.cache,c.invite,c.auth]),[
    ['/join','POST','error','no-store',exampleInvite,undefined],
  ]);
  assert.ok(!JSON.stringify(credentialed[0].body).includes(exampleInvite));
})().catch(err => {console.error(err); process.exitCode = 1;});
