// 상태 머신 시뮬레이션 공용 함수. AWS를 부르지 않고 ASL의 JSONata 식과 상태 전이만 실행한다.
// 지원: Pass·Task·Choice·Wait·Succeed·Fail, Assign·Output·Catch(ErrorEquals), Choice 규칙의 Assign. Retry는 건너뛴다.
const fs = require('fs');
const path = require('path');
const jsonata = require('jsonata');

const ROOT = path.resolve(__dirname, '..', '..'); // 저장소 루트

// 치환 값: --values <파일> 또는 SIM_VALUES 환경 변수, 없으면 values.example.json
function loadValues() {
  const i = process.argv.indexOf('--values');
  const file = i > 0 ? process.argv[i + 1] : process.env.SIM_VALUES || path.join(__dirname, 'values.example.json');
  const values = JSON.parse(fs.readFileSync(file, 'utf8'));
  return { file, values };
}

// Terraform templatefile 흉내: ${이름}을 값으로 바꾼다. 값 파일에 없는 자리표시자가 남으면 실패.
// templatefile은 ${ 뒤를 식으로, %{ 를 지시문으로 해석하므로 ${이름} 형태가 아닌 ${ 나 %{ 가 있으면 배포 때 깨진다. 여기서 먼저 막는다
function loadAsl(relPath, values) {
  const raw = fs.readFileSync(path.join(ROOT, relPath), 'utf8');
  const bad = [];
  raw.split('\n').forEach((line, i) => {
    for (const m of line.matchAll(/\$\{(?![a-z_][a-z0-9_]*\})|%\{/g)) bad.push(`${i + 1}행 "${line.slice(m.index, m.index + 12)}"`);
  });
  if (bad.length) throw new Error(`${relPath}: templatefile이 해석할 수 없는 \${ 또는 %{ — ${bad.join(', ')}`);
  const missing = new Set();
  const text = raw.replace(/\$\{(\w+)\}/g, (m, k) => {
    if (!(k in values)) missing.add(k);
    return values[k];
  });
  if (missing.size) throw new Error(`${relPath}: 값 파일에 없는 자리표시자 ${[...missing].join(', ')}`);
  return JSON.parse(text);
}

const loadJson = (relPath) => JSON.parse(fs.readFileSync(path.join(ROOT, relPath), 'utf8'));

async function ev(v, vars, states) {
  if (typeof v === 'string') {
    const m = v.match(/^\{%([\s\S]*)%\}$/);
    return m ? jsonata(m[1]).evaluate({}, { ...vars, states }) : v;
  }
  if (Array.isArray(v)) return Promise.all(v.map((x) => ev(x, vars, states)));
  if (v && typeof v === 'object') {
    const o = {};
    for (const [k, x] of Object.entries(v)) o[k] = await ev(x, vars, states);
    return o;
  }
  return v;
}

// 같은 Assign 블록 안에서는 이전 변수만 보인다. undefined가 되는 변수는 오류로 본다
async function assign(block, vars, states) {
  const add = await ev(block || {}, vars, states);
  for (const [k, x] of Object.entries(add)) if (x === undefined) throw new Error(`Assign ${k} is undefined`);
  return { ...vars, ...add };
}

// mocks: { 상태 이름: [응답, ...] | 함수(args, n) }. 응답은 Lambda Payload(또는 SDK 결과) 객체, 실패는 { error, cause }.
// 배열은 호출 순서대로 쓰고 끝나면 마지막 것을 반복한다. lambdaInvoke=false면 결과를 Payload로 감싸지 않는다
async function run(asl, input, mocks = {}) {
  let vars = {}, name = asl.StartAt, data = input;
  const calls = { args: {} }, trail = [];
  for (let step = 0; step < 1000; step++) {
    const s = asl.States[name];
    if (!s) throw new Error(`unknown state ${name}`);
    trail.push(name);
    if (s.Type === 'Pass') {
      const nv = await assign(s.Assign, vars, { input: data });
      data = s.Output !== undefined ? await ev(s.Output, vars, { input: data }) : data;
      vars = nv; name = s.Next;
    } else if (s.Type === 'Wait') {
      // 기다리지는 않는다. Timestamp 식은 계산해 calls.waits에 남긴다(WF2-2 WaitEntryOpen 확인용)
      if (s.Timestamp !== undefined) {
        calls.waits = calls.waits || {};
        calls.waits[name] = await ev(s.Timestamp, vars, { input: data });
      }
      name = s.Next;
    } else if (s.Type === 'Choice') {
      let next = s.Default, rule = null;
      for (const r of s.Choices) if (await ev(r.Condition, vars, { input: data })) { rule = r; next = r.Next; break; }
      if (!next) throw new Error(`States.NoChoiceMatched at ${name}`);
      if (rule && rule.Assign) vars = await assign(rule.Assign, vars, { input: data });
      name = next;
    } else if (s.Type === 'Task') {
      const args = await ev(s.Arguments, vars, { input: data });
      const n = (calls[name] = (calls[name] || 0) + 1);
      (calls.args[name] = calls.args[name] || []).push(args);
      const m = mocks[name];
      if (m === undefined) throw new Error(`no mock for ${name}`);
      const resp = typeof m === 'function' ? m(args, n) : m[Math.min(n, m.length) - 1];
      if (resp && resp.error) {
        const err = { Error: resp.error, Cause: resp.cause };
        const c = (s.Catch || []).find((c) => c.ErrorEquals.includes(err.Error) || c.ErrorEquals.includes('States.ALL'));
        if (!c) return { status: 'FAILED', end: name, error: err.Error, cause: err.Cause, trail, calls, vars };
        const st = { input: data, errorOutput: err };
        const nv = await assign(c.Assign, vars, st);
        data = c.Output !== undefined ? await ev(c.Output, vars, st) : err;
        vars = nv; name = c.Next;
      } else {
        const result = s.Resource === 'arn:aws:states:::lambda:invoke' ? { Payload: resp } : resp;
        const st = { input: data, result };
        const nv = await assign(s.Assign, vars, st);
        data = s.Output !== undefined ? await ev(s.Output, vars, st) : result;
        vars = nv; name = s.Next;
      }
    } else if (s.Type === 'Succeed') {
      return { status: 'SUCCEEDED', end: name, trail, calls, vars };
    } else if (s.Type === 'Fail') {
      return {
        status: 'FAILED', end: name, trail, calls, vars,
        error: await ev(s.Error, vars, { input: data }), cause: await ev(s.Cause, vars, { input: data }),
      };
    } else {
      throw new Error(`${s.Type} 상태는 run()이 지원하지 않는다(${name}). Parallel·Map은 ev()로 식만 확인한다`);
    }
  }
  throw new Error('too many steps');
}

function reporter() {
  let failures = 0;
  return {
    expect(label, cond, extra) {
      console.log(`${cond ? 'OK  ' : 'FAIL'} ${label}${extra ? '  ' + extra : ''}`);
      if (!cond) failures++;
    },
    finish() {
      console.log(`\n${failures === 0 ? 'ALL OK' : failures + ' FAILED'}`);
      process.exit(failures ? 1 : 0);
    },
  };
}

const collapse = (trail) => trail.join(' → ');

module.exports = { ROOT, loadValues, loadAsl, loadJson, ev, assign, run, reporter, collapse };
