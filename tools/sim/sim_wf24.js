// WF2-1 HostingStart · WF2-2 EventOpen · WF4 EventEnd를 가짜 Task 결과로 끝까지 실행해 경로를 확인한다(AWS 호출 없음).
// 정상 경로, health 실패 세 경로와 CloseEntry 되돌림, HasEventFile 세 갈래, CloseEvent Catch, 대기 횟수 초과, 틀린 입력.
// MR B: WF2-2 동결 확인 → T-60 대기 → 입장, WF4 KVS 키 삭제, WF2-2 entry_open_at 필수.
const { loadValues, loadAsl, loadJson, run, reporter } = require('./lib');

const { file, values } = loadValues();
const { expect, finish } = reporter();
const J = JSON.stringify;
const collapse = (t) => t.filter((x, i) => x !== t[i - 1]).join(' → ');
console.log(`값 파일: ${file}\n`);

const KVS_OK = { key: 'a8k2m9x3.k7f2m9qx4b1t', value: {} };
const kvsErr = (e, c) => ({ error: e, cause: J({ errorMessage: c, errorType: e }) });
const page = (state, status = 200, detail = '') => ({ state, status, detail });

(async () => {
  const HS = loadAsl('wf2-1/HostingStart.asl.json', values), EO = loadAsl('wf2-2/EventOpen.asl.json', values), EE = loadAsl('wf4/EventEnd.asl.json', values);
  const base = loadJson('wf2-1/HostingStart.input.json');
  // WF2-2는 entry_open_at이 필수다(event-open 스케줄 입력). 다른 두 흐름은 이 키를 보지 않는다
  const openBase = loadJson('wf2-2/EventOpen.input.json');

  console.log('=== WF2-1 HostingStart ===');
  let r = await run(HS, base, { OpenHosting: [KVS_OK], CheckPageOpen: [page('WAITING', 404), page('READY')] });
  expect('정상: WAITING 1번 뒤 READY → HostingStarted', r.end === 'HostingStarted', collapse(r.trail));
  console.log('     OpenHosting args   ', J(r.calls.args.OpenHosting[0].Payload));
  console.log('     CheckPageOpen args ', J(r.calls.args.CheckPageOpen[0].Payload));
  r = await run(HS, base, { OpenHosting: [KVS_OK], CheckPageOpen: [page('FAILED', 200, 'eventId mismatch: 999')] });
  expect('eventId 다름 → PageCheckFailed / EndpointCheckFailed', r.end === 'PageCheckFailed' && r.error === 'EndpointCheckFailed', r.cause);
  r = await run(HS, base, { OpenHosting: [KVS_OK], CheckPageOpen: () => page('WAITING', 404, '404 (edge not updated yet)') });
  expect('계속 WAITING → 18회 뒤 PageOpenTimedOut', r.end === 'PageOpenTimedOut' && r.calls.CheckPageOpen === 18, r.cause);
  r = await run(HS, base, { OpenHosting: [kvsErr('KvsKeyNotFound', 'key not found: a8k2m9x3.k7f2m9qx4b1t')] });
  expect('KVS 키 없음 → KvsFailed', r.end === 'KvsFailed' && r.error === 'KvsKeyNotFound', r.cause);

  console.log('\n=== WF2-2 EventOpen ===');
  const appOk = { state: 'READY', detail: 'sync=Synced, health=Healthy' };
  const patchOk = (sha) => ({ commitSha: sha, changed: true, fields: {} });
  const happy = {
    ScaleUpEvent: [patchOk('a'.repeat(40))], RefreshEventsAppSet: [{}],
    CheckEventApp: [{ state: 'WAITING', detail: 'health=Progressing' }, appOk],
    OpenEntry: [KVS_OK], CheckHealth: [page('WAITING', 503, 'gate entry-closed'), page('READY', 200, 'data.eventId matches')],
    FreezeEvent: [patchOk('b'.repeat(40))], RefreshFrozenAppSet: [{}],
    CheckFrozen: [{ state: 'WAITING', detail: 'autoSync=on' }, { state: 'READY', detail: 'autoSync=off' }],
  };
  r = await run(EO, loadJson('wf2-2/EventOpen.input.json'), happy);
  expect('정상 → EventOpened', r.end === 'EventOpened', collapse(r.trail));
  console.log('     ScaleUpEvent args  ', J(r.calls.args.ScaleUpEvent[0].Payload));
  console.log('     Refresh args       ', J(r.calls.args.RefreshEventsAppSet[0].Payload));
  console.log('     CheckEventApp args ', J(r.calls.args.CheckEventApp[0].Payload));
  console.log('     OpenEntry args     ', J(r.calls.args.OpenEntry[0].Payload));
  console.log('     CheckHealth args   ', J(r.calls.args.CheckHealth[0].Payload));
  console.log('     FreezeEvent args   ', J(r.calls.args.FreezeEvent[0].Payload));
  console.log('     CheckFrozen args   ', J(r.calls.args.CheckFrozen[0].Payload));
  const idx = (x) => r.trail.indexOf(x);
  expect('순서: 앱 준비 → FreezeEvent → 동결 확인 → WaitEntryOpen → OpenEntry → health → EventOpened',
    idx('IsEventAppReady') < idx('FreezeEvent') && idx('FreezeEvent') < idx('CheckFrozen') && idx('IsFrozen') < idx('WaitEntryOpen')
      && idx('WaitEntryOpen') < idx('OpenEntry') && idx('OpenEntry') < idx('CheckHealth') && r.end === 'EventOpened', collapse(r.trail));
  expect('CheckFrozen = appStatus expectAutoSync false + scaleUpExpect',
    J(r.calls.args.CheckFrozen[0].Payload) === J({ action: 'appStatus', appName: 'event-1043', expectValues: { scaledUp: true, stockLoad: true }, expectAutoSync: false }),
    J(r.calls.args.CheckFrozen[0].Payload));
  expect('WaitEntryOpen Timestamp = entry_open_at의 UTC(2026-11-01T09:00:00+09:00 → 00:00:00Z)',
    r.calls.waits && r.calls.waits.WaitEntryOpen === '2026-11-01T00:00:00Z', J(r.calls.waits));
  expect('CheckEventApp expectValues = set − frozen, acceptHealth 기본(없음), commitSha 없음',
    J(r.calls.args.CheckEventApp[0].Payload) === J({ action: 'appStatus', appName: 'event-1043', expectValues: { scaledUp: true, stockLoad: true } }),
    J(r.calls.args.CheckEventApp[0].Payload));
  r = await run(EO, loadJson('wf2-2/EventOpen.rerun.input.json'), happy);
  expect('재실행 stock_load_run: 2 → set에 stockLoadRun', J(r.calls.args.ScaleUpEvent[0].Payload.set) === J({ scaledUp: true, stockLoad: true, frozen: false, stockLoadRun: 2 }),
    J(r.calls.args.ScaleUpEvent[0].Payload.set));
  expect('재실행 stock_load_run: 2 → expectValues에도 stockLoadRun', J(r.calls.args.CheckEventApp[0].Payload.expectValues) === J({ scaledUp: true, stockLoad: true, stockLoadRun: 2 }),
    J(r.calls.args.CheckEventApp[0].Payload.expectValues));

  const toHealth = { ...happy, CheckHealth: null };
  const healthCases = [
    ['health FAILED(404 closed)', [page('FAILED', 404, 'gate closed (active is not true)')], 'EndpointCheckFailed', /^IsHealthy: https:\/\/a8k2m9x3\.k7f2m9qx4b1t\.tetraops\.cloud\/api\/issuance\/health 응답 404, gate closed/],
    ['health 시간 초과(18회)', () => page('WAITING', 503, 'gate entry-closed (KVS not at edge yet)'), 'HealthCheckTimedOut', /^IsHealthy: .* 마지막 503, .*확인 18회 \(3분 초과\)$/],
    ['CheckHealth Lambda 예외', [{ error: 'Lambda.Unknown', cause: 'Unhandled exception' }], 'Lambda.Unknown', /^CheckHealth: Unhandled exception$/],
  ];
  for (const [label, health, err, causeRe] of healthCases) {
    r = await run(EO, loadJson('wf2-2/EventOpen.input.json'), { ...toHealth, CheckHealth: health, CloseEntry: [KVS_OK] });
    const closeArgs = r.calls.args.CloseEntry ? r.calls.args.CloseEntry[0].Payload : null;
    expect(`${label} → CloseEntry → HealthCheckFailed, Error ${err}`,
      r.end === 'HealthCheckFailed' && r.trail.includes('CloseEntry') && r.error === err && causeRe.test(r.cause) && r.trail.indexOf('FreezeEvent') < r.trail.indexOf('OpenEntry'),
      `cause="${r.cause}"`);
    expect(`    CloseEntry가 entryOpen: false를 씀`, closeArgs && closeArgs.entryOpen === false && closeArgs.action === 'patch', J(closeArgs));
    r = await run(EO, loadJson('wf2-2/EventOpen.input.json'), { ...toHealth, CheckHealth: health,
      CloseEntry: [kvsErr('ConflictException', 'An error occurred (ConflictException) when calling PutKey')] });
    expect(`${label} + CloseEntry 실패 → 원래 Error ${err} 유지, Cause에 되돌림 실패 덧붙음`,
      r.end === 'HealthCheckFailed' && r.error === err && causeRe.test(r.cause.split(' / CloseEntry')[0]) && r.cause.includes(' / CloseEntry: entryOpen을 되돌리지 못함 ConflictException: '),
      `cause="${r.cause}"`);
  }
  r = await run(EO, openBase, { ...happy, CheckFrozen: () => ({ state: 'WAITING', detail: 'autoSync=on' }) });
  expect('동결 안 됨 → 20회 뒤 FreezeTimedOut, 입장 열지 않음',
    r.end === 'FreezeTimedOut' && r.error === 'FreezeTimedOut' && r.calls.CheckFrozen === 20 && !r.trail.includes('OpenEntry') && /^IsFrozen: .*확인 20회 \(5분 초과\), 입장 열지 않음$/.test(r.cause), r.cause);
  r = await run(EO, openBase, { ...happy, CheckFrozen: [{ state: 'DEGRADED', detail: 'health=Degraded' }] });
  expect('동결 확인 중 DEGRADED → EventAppDegraded(Cause IsFrozen), 입장 안 함',
    r.end === 'EventAppDegraded' && !r.trail.includes('OpenEntry') && r.cause.startsWith('IsFrozen: '), r.cause);
  r = await run(EO, openBase, { ...happy, FreezeEvent: [{ error: 'GitLabTransientError', cause: 'GitLab 502' }] });
  expect('FreezeEvent 실패 → GitOpsFailed, 입장 안 함·되돌림 없음',
    r.end === 'GitOpsFailed' && r.cause === 'FreezeEvent: GitLab 502' && !r.trail.includes('OpenEntry') && !r.trail.includes('CloseEntry'), r.cause);
  r = await run(EO, loadJson('wf2-2/EventOpen.input.json'), { ...happy, CheckEventApp: [{ state: 'DEGRADED', detail: 'health=Degraded' }] });
  expect('재고 Job 실패 DEGRADED → EventAppDegraded(OpenEntry 안 함, Cause IsEventAppReady)',
    r.end === 'EventAppDegraded' && !r.trail.includes('OpenEntry') && r.cause.startsWith('IsEventAppReady: '), r.cause);
  r = await run(EO, loadJson('wf2-2/EventOpen.input.json'), { ...happy, ScaleUpEvent: [{ error: 'EventFileNotFound', cause: 'file not found: events/dev/1043.yaml' }] });
  expect('이벤트 파일 없음 → GitOpsFailed', r.end === 'GitOpsFailed' && r.error === 'EventFileNotFound', r.cause);

  console.log('\n=== WF4 EventEnd ===');
  const fileWith = (fields) => ({ exists: true, fields });
  const endBase = {
    CloseEvent: [KVS_OK], CheckClosed: [page('WAITING', 503, 'gate entry-closed'), page('READY', 404, 'gate closed')],
    StartAggregate: [patchOk('c'.repeat(40))], RefreshForAggregate: [{}],
    CheckAggregate: [{ state: 'WAITING', detail: 'Progressing' }, appOk],
    DeleteEventFile: [{ deleted: true, commitSha: 'd'.repeat(40) }], RefreshEventsAppSet: [{}],
    CheckAppRemoved: [{ state: 'WAITING', detail: 'app deleting' }, { state: 'READY', detail: 'app not found' }],
    DeleteEventKvs: [{ key: 'a8k2m9x3.k7f2m9qx4b1t', deleted: true }],
  };
  r = await run(EE, loadJson('wf4/EventEnd.input.json'), { ...endBase, ReadEventFile: [fileWith({ eventId: 1043, scaledUp: true, frozen: true })] });
  expect('그 밖(scaledUp true) → StartAggregate → … → EventEnded',
    r.end === 'EventEnded' && ['StartAggregate', 'RefreshForAggregate', 'DeleteEventFile', 'CheckAppRemoved'].every((x) => r.trail.includes(x)), collapse(r.trail));
  for (const st of ['CloseEvent', 'CheckClosed', 'ReadEventFile', 'StartAggregate', 'RefreshForAggregate', 'CheckAggregate', 'DeleteEventFile', 'RefreshEventsAppSet', 'CheckAppRemoved', 'DeleteEventKvs']) {
    console.log(`     ${st.padEnd(20)}`, J(r.calls.args[st][0].Payload));
  }
  expect('CloseEvent = active·entryOpen false(eventId 유지)',
    J(r.calls.args.CloseEvent[0].Payload) === J({ action: 'patch', key: 'a8k2m9x3.k7f2m9qx4b1t', eventId: 1043, active: false, entryOpen: false }), J(r.calls.args.CloseEvent[0].Payload));
  expect('앱 삭제 확인 뒤 DeleteEventKvs(kvs delete) → EventEnded',
    J(r.calls.args.DeleteEventKvs[0].Payload) === J({ action: 'delete', key: 'a8k2m9x3.k7f2m9qx4b1t', eventId: 1043 })
      && r.trail.indexOf('IsAppRemoved') < r.trail.indexOf('DeleteEventKvs') && r.end === 'EventEnded', collapse(r.trail));
  r = await run(EE, loadJson('wf4/EventEnd.input.json'), { ...endBase, ReadEventFile: [fileWith({ scaledUp: true })], DeleteEventKvs: [{ key: 'k', deleted: false }] });
  expect('키가 이미 없음(deleted false) → EventEnded', r.end === 'EventEnded', collapse(r.trail));
  r = await run(EE, loadJson('wf4/EventEnd.input.json'), { ...endBase, ReadEventFile: [fileWith({ scaledUp: true })], DeleteEventKvs: [kvsErr('KvsKeyConflict', 'key a8k2m9x3.k7f2m9qx4b1t belongs to eventId 999, not 1043')] });
  expect('키가 다른 eventId → KvsFailed(지우지 않음)', r.end === 'KvsFailed' && r.error === 'KvsKeyConflict' && r.cause.startsWith('DeleteEventKvs: '), r.cause);
  expect('CheckAggregate expectValues = set − frozen, commitSha 없음',
    J(r.calls.args.CheckAggregate[0].Payload) === J({ action: 'appStatus', appName: 'event-1043', expectValues: { aggregate: true } }),
    J(r.calls.args.CheckAggregate[0].Payload));
  r = await run(EE, loadJson('wf4/EventEnd.rerun.input.json'), { ...endBase, ReadEventFile: [fileWith({ eventId: 1043, scaledUp: true })] });
  expect('재실행 aggregate_run: 2 → set에 aggregateRun', J(r.calls.args.StartAggregate[0].Payload.set) === J({ frozen: false, aggregate: true, aggregateRun: 2 }),
    J(r.calls.args.StartAggregate[0].Payload.set));
  expect('재실행 aggregate_run: 2 → expectValues에도 aggregateRun', J(r.calls.args.CheckAggregate[0].Payload.expectValues) === J({ aggregate: true, aggregateRun: 2 }),
    J(r.calls.args.CheckAggregate[0].Payload.expectValues));

  r = await run(EE, loadJson('wf4/EventEnd.input.json'), { ...endBase, ReadEventFile: [{ exists: false, fields: null }] });
  expect('파일 없음 → RefreshEventsAppSet → 앱 삭제 확인 → EventEnded(집계·삭제 안 함)',
    r.end === 'EventEnded' && !r.trail.includes('StartAggregate') && !r.trail.includes('DeleteEventFile') && r.trail.includes('CheckAppRemoved'), collapse(r.trail));
  for (const [label, fields] of [['scaledUp false', { eventId: 1043, scaledUp: false }], ['scaledUp 키 없음', { eventId: 1043 }]]) {
    r = await run(EE, loadJson('wf4/EventEnd.input.json'), { ...endBase, ReadEventFile: [fileWith(fields)] });
    expect(`${label} → DeleteEventFile로 바로(집계 안 함) → EventEnded`,
      r.end === 'EventEnded' && !r.trail.includes('StartAggregate') && r.trail.includes('DeleteEventFile'), collapse(r.trail));
  }
  r = await run(EE, loadJson('wf4/EventEnd.input.json'), { ...endBase, CloseEvent: [kvsErr('KvsKeyNotFound', 'key not found')],
    ReadEventFile: [fileWith({ eventId: 1043, scaledUp: true })] });
  expect('CloseEvent KvsKeyNotFound → WaitClosed로 이어감 → EventEnded', r.end === 'EventEnded' && r.trail[r.trail.indexOf('CloseEvent') + 1] === 'WaitClosed', collapse(r.trail));
  for (const e of ['KvsKeyConflict', 'ConflictException', 'Lambda.Unknown']) {
    r = await run(EE, loadJson('wf4/EventEnd.input.json'), { ...endBase, CloseEvent: [kvsErr(e, 'x')] });
    expect(`CloseEvent ${e} → KvsFailed`, r.end === 'KvsFailed' && r.error === e && r.cause.startsWith('CloseEvent: '), r.cause);
  }
  r = await run(EE, loadJson('wf4/EventEnd.input.json'), { ...endBase, ReadEventFile: [fileWith({ scaledUp: true })], CheckAggregate: [{ state: 'DEGRADED', detail: 'health=Degraded' }] });
  expect('집계 Job 실패 → AggregateFailed / EventAppDegraded, 파일 안 지움', r.end === 'AggregateFailed' && r.error === 'EventAppDegraded' && !r.trail.includes('DeleteEventFile'), r.cause);
  r = await run(EE, loadJson('wf4/EventEnd.input.json'), { ...endBase, ReadEventFile: [fileWith({ scaledUp: true })], CheckAggregate: () => ({ state: 'WAITING', detail: 'Progressing' }) });
  expect('집계 계속 WAITING → 60회 뒤 AggregateTimedOut', r.end === 'AggregateTimedOut' && r.calls.CheckAggregate === 60, r.cause);
  r = await run(EE, loadJson('wf4/EventEnd.input.json'), { ...endBase, ReadEventFile: [fileWith({ scaledUp: false })], CheckAppRemoved: () => ({ state: 'WAITING', detail: 'app still exists' }) });
  expect('앱이 안 사라짐 → 20회 뒤 AppRemoveTimedOut', r.end === 'AppRemoveTimedOut' && r.calls.CheckAppRemoved === 20, r.cause);
  r = await run(EE, loadJson('wf4/EventEnd.input.json'), { ...endBase, CheckClosed: () => page('WAITING', 503, 'gate entry-closed') });
  expect('닫힘이 엣지에 안 보임 → 18회 뒤 EventCloseTimedOut', r.end === 'EventCloseTimedOut' && r.calls.CheckClosed === 18, r.cause);

  console.log('\n=== 틀린 입력 → InvalidInput (세 흐름) ===');
  const bad = {
    '키 전부 없음': {}, 'event_id 문자열': { ...base, event_id: '1043' }, 'event_id 0': { ...base, event_id: 0 },
    'tenant_id 11자': { ...base, tenant_id: 'k7f2m9qx4b1' }, 'slug 대문자': { ...base, slug: 'A8K2M9X3' },
    'stock_load_run 1': { ...base, stock_load_run: 1 }, 'stock_load_run "2"': { ...base, stock_load_run: '2' },
    'aggregate_run 2.5': { ...base, aggregate_run: 2.5 }, 'aggregate_run null': { ...base, aggregate_run: null },
  };
  // entry_open_at: WF2-2만 본다(필수). 다른 흐름은 무시
  const badEntry = {
    'entry_open_at 없음': base, 'entry_open_at +009:00': { ...base, entry_open_at: '2026-11-01T09:00:00+009:00' },
    'entry_open_at Z': { ...base, entry_open_at: '2026-11-01T00:00:00Z' }, 'entry_open_at 오프셋 없음': { ...base, entry_open_at: '2026-11-01T09:00:00' },
    'entry_open_at 2월 30일': { ...base, entry_open_at: '2026-02-30T09:00:00+09:00' }, 'entry_open_at 숫자': { ...base, entry_open_at: 1 },
  };
  for (const [label, inp] of Object.entries(badEntry)) {
    const rr = await run(EO, inp, {});
    expect(`WF2-2 ${label} → InvalidInput(entry_open_at)`, rr.end === 'InvalidInput' && rr.cause === 'ValidateInput: 형식이 틀린 입력 키: entry_open_at', rr.cause);
  }
  for (const [label, inp] of Object.entries(bad)) {
    const outs = [];
    for (const [nm, asl] of [['WF2-1', HS], ['WF2-2', EO], ['WF4', EE]]) {
      // 검사를 통과하면 첫 Task에서 가짜 응답이 없어 멈춘다 → PASS
      const rr = await run(asl, inp, {}).catch((e) => ({ end: e.message.startsWith('no mock') ? 'PASS' : 'ERROR ' + e.message }));
      outs.push(`${nm}=${rr.end === 'InvalidInput' ? rr.cause.replace('ValidateInput: 형식이 틀린 입력 키: ', '') : rr.end}`);
    }
    console.log(`     ${label.padEnd(22)} ${outs.join(' | ')}`);
  }
  // 다른 흐름의 선택 키는 무시
  r = await run(HS, { ...base, stock_load_run: 'x' }, { OpenHosting: [KVS_OK], CheckPageOpen: [page('READY')] });
  expect('WF2-1은 stock_load_run을 보지 않음', r.end === 'HostingStarted');
  r = await run(EO, { ...openBase, aggregate_run: 'x' }, happy);
  expect('WF2-2는 aggregate_run을 보지 않음', r.end === 'EventOpened');

  finish();
})().catch((e) => { console.error('ERROR', e); process.exit(1); });
