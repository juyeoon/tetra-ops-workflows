// WF1-2 EventRegister.asl.json의 JSONata 식을 예시 입력과 틀린 입력으로 평가한다.
// Parallel·Map이 있어 run()으로 끝까지 돌리지 않고, Init·Task Arguments·Catch·Fail 식을 상태별로 확인한다.
const { loadValues, loadAsl, loadJson, ev, assign, reporter } = require('./lib');

const { file, values } = loadValues();
const asl = loadAsl('wf1-2/EventRegister.asl.json', values);
const baseInput = loadJson('wf1-2/EventRegister.input.json');
const S = asl.States;
const br = (i) => S.PrepareEventAssets.Branches[i].States;
const { expect, finish } = reporter();
const J = JSON.stringify;

// JSONata와 따로 계산한 start_at − 90분(KST 문자열을 UTC처럼 다뤄 시간대 영향 없이 뺀다)
function minus90(s) {
  // const d = new Date(Date.parse(s + 'Z') - 90 * 60 * 1000); // TEST-LEAD 원래 값
  const d = new Date(Date.parse(s + 'Z') - 25 * 60 * 1000); // TEST-LEAD 시험용 25분
  return d.toISOString().slice(0, 19);
}
// 입장 시각 = start_at − 60분, KST 오프셋 붙임(event.json entryOpenAt = 스케줄 entry_open_at)
function minus60kst(s) {
  // return new Date(Date.parse(s + 'Z') - 60 * 60 * 1000).toISOString().slice(0, 19) + '+09:00'; // TEST-LEAD 원래 값
  return new Date(Date.parse(s + 'Z') - 15 * 60 * 1000).toISOString().slice(0, 19) + '+09:00'; // TEST-LEAD 시험용 15분
}

(async () => {
  console.log(`값 파일: ${file}\n`);
  console.log('=== 예시 입력 ===');
  const vars = await assign(S.Init.Assign, {}, { input: baseInput });
  expect('inputErrors 없음 → PrepareEventAssets', vars.inputErrors === '' && (await ev(S.ValidateInput.Choices[0].Condition, vars, {})));
  expect('bannerExt / liveFolder / kvsKey', vars.bannerExt === 'png' && vars.liveFolder === 'events/live/1043/' && vars.kvsKey === 'a8k2m9x3.k7f2m9qx4b1t');
  expect('event-open = start_at − 90분', vars.eventOpenScheduleAt === minus90(baseInput.start_at), vars.eventOpenScheduleAt);

  const copy = await ev(br(0).CopyEventTemplate.Arguments, vars, {});
  expect('CopyEventTemplate', copy.Payload.sourceBucket === values.template_bucket && copy.Payload.destPrefix === 'events/live/1043/', J(copy.Payload));
  const banner = await ev(br(1).CopyEventBanner.Arguments, vars, {});
  expect('CopyEventBanner', banner.Key === 'events/live/1043/banner.png', J(banner));
  expect('CopyEventBanner 메타데이터 REPLACE · Cache-Control 60초 · image/png',
    banner.MetadataDirective === 'REPLACE' && banner.CacheControl === 'public, max-age=0, s-maxage=60' && banner.ContentType === 'image/png', J(banner));
  const commit = await ev(br(2).CommitEventValues.Arguments, vars, {});
  expect('CommitEventValues fields', J(Object.keys(commit.Payload.fields)) === J(['eventId', 'tenantId', 'slug', 'trafficPlan', 'scaledUp', 'stockLoad', 'aggregate', 'frozen']) && commit.Payload.fields.eventId === 1043,
    J(commit.Payload.fields));
  // 반영 확인은 커밋 SHA가 아니라 앱 valuesObject로: 파일에 쓴 값에서 frozen만 빼고, scaledUp: false라 Suspended(차트가 바뀌어도 되게 Healthy도)를 완료로 본다
  const appCheck = await ev(br(2).CheckEventAppStatus.Arguments, vars, {});
  const { frozen, ...written } = commit.Payload.fields;
  expect('CheckEventAppStatus expectValues = 파일 값 − frozen', J(appCheck.Payload.expectValues) === J(written) && !('commitSha' in appCheck.Payload),
    J(appCheck.Payload));
  expect('CheckEventAppStatus acceptHealth = [Suspended, Healthy]', J(appCheck.Payload.acceptHealth) === J(['Suspended', 'Healthy']), J(appCheck.Payload.acceptHealth));
  expect('CommitEventValues가 commitSha를 Assign하지 않음', !br(2).CommitEventValues.Assign);
  const json = await ev(S.WriteEventJson.Arguments, vars, {});
  expect('WriteEventJson key', json.Payload.key === 'events/live/1043/event.json');
  // expect('WriteEventJson entryOpenAt = start_at − 60분 +09:00', json.Payload.entryOpenAt === '2026-11-01T09:00:00+09:00', json.Payload.entryOpenAt); // TEST-LEAD 원래 값
  expect('WriteEventJson entryOpenAt = start_at − 15분 +09:00', json.Payload.entryOpenAt === '2026-11-01T09:45:00+09:00', json.Payload.entryOpenAt); // TEST-LEAD 시험용
  const kvs = await ev(S.PutEventKvs.Arguments, vars, {});
  expect('PutEventKvs init', J(kvs.Payload) === J({ action: 'init', key: 'a8k2m9x3.k7f2m9qx4b1t', eventId: 1043 }), J(kvs.Payload));
  const items = await ev(S.CreateSchedules.Items, vars, {});
  for (const item of items) {
    const a = await ev(S.CreateSchedules.ItemProcessor.States.CreateEventSchedule.Arguments, vars, { input: item });
    console.log('     ', a.Name.padEnd(20), a.ScheduleExpression, '→', a.Target.Arn.split(':').pop(), a.Target.Input);
    expect(`    ${a.Name} DeadLetterConfig = scheduler_dlq_arn`, J(a.Target.DeadLetterConfig) === J({ Arn: values.scheduler_dlq_arn }), J(a.Target.DeadLetterConfig));
    expect(`    ${a.Name} RetryPolicy 3600초 · 20회`, J(a.Target.RetryPolicy) === J({ MaximumEventAgeInSeconds: 3600, MaximumRetryAttempts: 20 }), J(a.Target.RetryPolicy));
  }
  const inputs = [];
  for (const item of items) inputs.push(JSON.parse((await ev(S.CreateSchedules.ItemProcessor.States.CreateEventSchedule.Arguments, vars, { input: item })).Target.Input));
  expect('event-open 입력에만 entry_open_at(= WriteEventJson entryOpenAt)',
    inputs[1].entry_open_at === json.Payload.entryOpenAt && !('entry_open_at' in inputs[0]) && !('entry_open_at' in inputs[2]) && Object.keys(inputs[0]).length === 3,
    J(inputs));
  expect('스케줄 3개 시각', J(items.map((i) => i.at)) === J([baseInput.hosting_start_at, minus90(baseInput.start_at), baseInput.hosting_end_at]));

  console.log('\n=== Catch → Fail Cause ===');
  const err = { Error: 'KvsKeyConflict', Cause: 'key belongs to eventId 999' };
  const fv = await assign(S.PutEventKvs.Catch[0].Assign, vars, { input: {}, errorOutput: err });
  expect('KvsFailed Cause', (await ev(S.KvsFailed.Cause, fv, { input: err })) === 'PutEventKvs: key belongs to eventId 999');
  const cs = S.CreateSchedules.ItemProcessor.States;
  const sv = await assign(cs.CreateEventSchedule.Catch[1].Assign, vars, { input: items[1], errorOutput: err });
  expect('ScheduleFailed Cause에 스케줄 이름', (await ev(cs.ScheduleFailed.Cause, sv, { input: err })).startsWith('CreateEventSchedule(event-open-1043): '));

  console.log('\n=== 틀린 입력 → InvalidInput ===');
  const cases = {
    '키 전부 없음': [{}, 13],
    'event_id 문자열': [{ event_id: '1043' }, ['event_id']],
    '배너 확장자 없음': [{ banner_image_path: 'assets/banners/1043/banner' }, ['banner_image_path']],
    '배너 확장자 bmp': [{ banner_image_path: 'assets/banners/1043/banner.bmp' }, ['banner_image_path']],
    '배너 확장자 svg': [{ banner_image_path: 'assets/banners/1043/banner.svg' }, ['banner_image_path']],
    // 'hosting_start_at이 start_at − 89분': [{ hosting_start_at: '2026-11-01T08:31:00' }, ['hosting_start_at']], // TEST-LEAD 원래 값
    'hosting_start_at이 start_at − 24분': [{ hosting_start_at: '2026-11-01T09:36:00' }, ['hosting_start_at']], // TEST-LEAD 시험용
    'hosting_start_at이 start_at 뒤': [{ hosting_start_at: '2026-11-01T11:00:00' }, ['hosting_start_at']],
    'hosting_start_at 형식 틀림(순서 검사와 중복 없이 한 번)': [{ hosting_start_at: '2026-10-31 10:00' }, ['hosting_start_at']],
    'traffic_plan_code BASIC': [{ traffic_plan_code: 'BASIC' }, ['traffic_plan_code']],
    'API 현재 형식(오프셋·초 없음)': [{ start_at: '2026-11-01T10:00+09:00' }, ['start_at']],
    'name 공백': [{ name: '   ' }, ['name']],
    'layout_config 빈 객체': [{ layout_config: {} }, ['layout_config']],
  };
  for (const [label, [patch, want]] of Object.entries(cases)) {
    const input = label === '키 전부 없음' ? {} : { ...baseInput, ...patch };
    const v = await assign(S.Init.Assign, {}, { input });
    const got = v.inputErrors ? v.inputErrors.split(', ') : [];
    const ok = typeof want === 'number' ? got.length === want : J(got) === J(want);
    expect(label, ok && !(await ev(S.ValidateInput.Choices[0].Condition, v, {})), v.inputErrors);
  }

  console.log('\n=== 통과해야 하는 경계 ===');
  for (const [label, patch, type] of [
    // ['hosting_start_at = start_at − 90분 정확히', { hosting_start_at: '2026-11-01T08:30:00' }, 'image/png'], // TEST-LEAD 원래 값
    ['hosting_start_at = start_at − 25분 정확히', { hosting_start_at: '2026-11-01T09:35:00' }, 'image/png'], // TEST-LEAD 시험용
    ['배너 대문자 .PNG', { banner_image_path: 'assets/banners/1043/banner.PNG' }, 'image/png'],
    ['배너 .jpg', { banner_image_path: 'assets/banners/1043/banner.jpg' }, 'image/jpeg'],
    ['배너 .jpeg', { banner_image_path: 'assets/banners/1043/banner.jpeg' }, 'image/jpeg'],
    ['배너 .gif', { banner_image_path: 'assets/banners/1043/banner.gif' }, 'image/gif'],
    ['배너 .webp', { banner_image_path: 'assets/banners/1043/banner.webp' }, 'image/webp'],
  ]) {
    const v = await assign(S.Init.Assign, {}, { input: { ...baseInput, ...patch } });
    expect(`${label} → 통과, ContentType ${type}`, v.inputErrors === '' && v.bannerContentType === type, `${v.inputErrors} / ${v.bannerContentType}`);
  }

  console.log('\n=== event-open · 입장 시각 경계 ===');
  for (const s of ['2026-11-01T01:00:00', '2026-03-01T00:30:00', '2028-03-01T01:15:30', '2026-12-31T23:59:59']) {
    const v = await assign(S.Init.Assign, {}, { input: { ...baseInput, start_at: s } });
    expect(`${s} → ${v.eventOpenScheduleAt}`, v.eventOpenScheduleAt === minus90(s));
    expect(`    entryOpenAt ${v.entryOpenAt}`, v.entryOpenAt === minus60kst(s));
  }
  finish();
})().catch((e) => { console.error('ERROR', e); process.exit(1); });
