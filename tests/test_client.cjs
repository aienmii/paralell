const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {spawn} = require('node:child_process');
const {webcrypto} = require('node:crypto');

const root = path.resolve(__dirname, '..');
const child = spawn(process.env.PYTHON || (process.platform === 'win32' ? 'python' : 'python3'), ['server.py', '--demo', '--port', '0'], {cwd:root});
const nodes = new Map();
function node(id) {
  if (!nodes.has(id)) nodes.set(id, {value:'', disabled:false, hidden:true, textContent:'', innerHTML:'', addEventListener(){}, setAttribute(){}, focus(){}, classList:{add(){},remove(){},toggle(){}}});
  return nodes.get(id);
}
const storage = new Map();
const requests = [];
let base;
const context = vm.createContext({
  console, setTimeout, clearTimeout, performance, TextDecoder, AbortController, AbortSignal,
  crypto:webcrypto, URL, Blob,
  document:{getElementById:node, addEventListener(){}, querySelectorAll(){return [];}},
  localStorage:{setItem:(k,v)=>storage.set(k,v), getItem:k=>storage.get(k)||null},
  requestAnimationFrame:callback=>setTimeout(callback,0), cancelAnimationFrame:clearTimeout,
  fetch:(url, options)=>{
    if(options?.body) requests.push(JSON.parse(options.body));
    return fetch(new URL(url,base), options);
  },
});
const run = code => vm.runInContext(code, context);

(async()=>{
  base = await new Promise((resolve,reject)=>{
    let output=''; const timer=setTimeout(()=>reject(new Error('Server did not start')),5000);
    child.stdout.on('data',data=>{output+=data; const match=output.match(/localhost:(\d+)/);if(match){clearTimeout(timer);resolve('http://127.0.0.1:'+match[1]);}});
    child.on('error',reject);
    child.on('exit',code=>{if(!base)reject(new Error('Server exited: '+code));});
  });
  const code = fs.readFileSync(path.join(root,'web/app.js'),'utf8').replace(/init\(\);\s*$/, '');
  run(code);
  run('renderAll=()=>{}; renderModels=()=>{}; updateControls=()=>{}; updateAssistant=()=>{};');

  // Escaped HTML and basic Markdown, including hostile model output.
  const rendered = run('markdown(\'<img src=x onerror="alert(1)"> **bold**\\n\\n```html\\n<script>alert(1)</script>\\n```\')');
  assert.ok(!rendered.includes('<img'));
  assert.ok(!rendered.includes('<script>'));
  assert.ok(rendered.includes('<strong>bold</strong>'));
  assert.ok(rendered.includes('&lt;script&gt;'));

  run(`state.settings={provider:'demo',system:'Be helpful.',temperature:0.7};
    state.sessions=[{id:'test',title:'New comparison',provider:'demo',selected:['demo/concise','demo/detailed','demo/practical'],threads:{}}];
    state.active='test';
    state.models=session().selected.map(id=>({id}));`);
  node('prompt').value='A shared first prompt';
  const first = run('sendPrompt()');
  assert.equal(run('state.controllers.size'),3, 'All three streams start together');
  await first;
  assert.equal(requests.length,3);
  assert.ok(requests.every(r=>r.messages.length===2 && r.messages[1].content==='A shared first prompt'));
  assert.equal(run('Object.values(session().threads).filter(t=>t.at(-1).status==="complete").length'),3);

  node('prompt').value='A shared follow-up';
  await run('sendPrompt()');
  const expected={'demo/concise':'A concise approach','demo/detailed':'Break it down','demo/practical':'Try this next'};
  for(const request of requests.slice(3)){
    assert.equal(request.messages.length,4);
    assert.ok(request.messages[2].content.includes(expected[request.model]), 'Only this model’s own answer becomes context');
    assert.equal(request.messages[3].content,'A shared follow-up');
  }
  assert.equal(JSON.parse(storage.get('parallel.workspace.v1')).sessions[0].threads['demo/concise'].length,4);

  // A newly selected model gets the next prompt, with no other model's history.
  run("session().selected=['demo/new']; state.models=[{id:'demo/new'}];");
  node('prompt').value='A fresh model';
  await run('sendPrompt()');
  assert.equal(requests.at(-1).messages.length,2);
  assert.equal(run('session().threads["demo/new"].at(-1).status'),'error');
  // Retrying a failed model does not add a second user message.
  await run('retryModel("demo/new")');
  assert.equal(run('session().threads["demo/new"].length'),2);
  assert.equal(run('session().threads["demo/concise"].length'),4);

  // Stop leaves the completed history intact and excludes interrupted turns
  // from a later request to the same model.
  run("session().selected=['demo/concise']; state.models=[{id:'demo/concise'}];");
  node('prompt').value='An interrupted turn';
  const interrupted=run('sendPrompt()');
  await new Promise(resolve=>setTimeout(resolve,100));
  await run('sendPrompt()'); // While busy, the same action is Stop.
  await interrupted;
  assert.equal(run('session().threads["demo/concise"].at(-1).status'),'stopped');
  node('prompt').value='Continue after stopping';
  await run('sendPrompt()');
  assert.equal(requests.at(-1).messages.length,6);
  assert.ok(!requests.at(-1).messages.some(m=>m.content==='An interrupted turn'));
  assert.equal(run('session().threads["demo/concise"].at(-1).status'),'complete');

  // Browser persistence repairs an interrupted generation after reload.
  run('session().threads["demo/concise"].at(-1).status="streaming"; persist(); state.sessions=[]; readSaved();');
  assert.equal(run('session().threads["demo/concise"].at(-1).status'),'stopped');
  console.log('PASS: client parallel streams, isolated follow-ups, new-model context, safe Markdown, persistence, errors, retry, and stop. DOM rendering is not covered.');
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(()=>{child.kill();});
