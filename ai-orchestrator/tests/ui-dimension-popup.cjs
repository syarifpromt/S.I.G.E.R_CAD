const fs = require('fs'), vm = require('vm'), assert = require('assert/strict');
const {parseHTML} = require('linkedom');
const {document, window} = parseHTML('<html><body><main></main></body></html>');
window.HTMLElement.prototype.focus = function() {};
const source = fs.readFileSync(require('path').join(__dirname, '../ui/app.js'), 'utf8');
const start = source.indexOf('  function attachDimensionAnswers('), end = source.indexOf('  async function sendMessage(', start);
const submitted = [], storage = new Map();
let accepted = false;
const state = {activeChatId:'chat1', isGenerating:false, serverBusy:false};
let refreshCalls = 0;
const context = vm.createContext({document, state, FormData, setTimeout,
  fetch:async url => { if (url === '/api/capabilities') return {ok:true,json:async()=>({api_capabilities:{clarification_choices:1}})}; refreshCalls++; return {ok:true, json:async () => ({question:{options:[
    {label:'Rata belakang',value:'Rata belakang alas',recommended:true,reason:'Tampak samping'},
    {label:'Ikuti kuping',value:'Mengikuti batas kuping',recommended:false,reason:'Alternatif acuan'}],recommended_answer:'Rata belakang alas'}})}; },
  localStorage:{getItem:k=>storage.get(k)||null, setItem:(k,v)=>storage.set(k,v)},
  sendMessage:async args => {submitted.push(args); return accepted;}});
vm.runInContext(source.slice(start, end) + '\nthis.attach = attachDimensionAnswers;', context);
const data = {questions:[1,2,3].map(i=>({id:'dimension_'+i, question:'Ukuran '+i+'?', recommended_answer:i+' mm <script>', options:[{value:i+' mm <script>',label:'Opsi A',recommended:true},{value:(i+1)+' mm',label:'Opsi B'}], why_needed:'Dua bentuk berbeda'}))};
const mount = () => {const main = document.querySelector('main'); main.replaceChildren(); context.attach(main, data); return main;};
const click = selector => document.querySelector(selector).click();
const tick = () => new Promise(resolve=>setImmediate(resolve));
(async () => {
  mount();
  assert.equal(document.querySelectorAll('.dimension-card').length, 1);
  assert.equal(document.querySelectorAll('[role=dialog]').length, 0);
  assert.equal(document.querySelectorAll('.dimension-recommended-badge svg').length, 1);
  assert.match(document.querySelector('.dimension-recommended-badge').textContent, /Rekomendasi AI/);
  assert.match(document.querySelector('h3').textContent, /Ukuran 1/);
  click('.dimension-next'); assert.match(document.querySelector('[role=alert]').textContent, /Pilih opsi/);
  click('.dimension-choice'); assert.equal(submitted.length, 0);
  click('.dimension-next'); assert.match(document.querySelector('h3').textContent, /Ukuran 2/);
  const choices = document.querySelectorAll('.dimension-choice'); choices[choices.length-1].click();
  const input = document.querySelector('textarea'); input.value = '14 mm'; input.dispatchEvent(new window.Event('input'));
  click('.dimension-next'); assert.match(document.querySelector('h3').textContent, /Ukuran 3/);
  mount(); assert.match(document.querySelector('h3').textContent, /Ukuran 3/);
  click('.dimension-answer-actions button'); assert.equal(document.querySelector('textarea').value, '14 mm');
  click('.dimension-next'); click('.dimension-choice'); click('.dimension-next'); await tick();
  assert.match(document.querySelector('[role=alert]').textContent, /belum terkirim/);
  accepted = true; click('.dimension-next'); await tick();
  assert.equal(submitted.at(-1).designAnswers.length, 3);
  assert.equal(submitted.at(-1).designAnswers[1].answer, '14 mm');
  assert.match(document.querySelector('.dimension-card').textContent, /terkonfirmasi/);
  mount(); assert.equal(document.querySelector('.dimension-next'), null);
  assert.equal(document.querySelectorAll('script').length, 0);
  state.activeChatId = 'chat2'; mount(); assert.match(document.querySelector('h3').textContent, /Ukuran 1/);
  context.attach(document.createElement('div'), {questions:[]});
  const old = document.createElement('div'); document.querySelector('main').replaceChildren(old);
  context.attach(old, {questions:[{id:'dimension_old', question:'Posisi bibir?'}]});
  click('.dimension-choice'); const custom = document.querySelector('textarea');
  custom.value = 'Draft pengguna'; custom.dispatchEvent(new window.Event('input'));
  await new Promise(resolve=>setTimeout(resolve,15)); await tick();
  assert.equal(refreshCalls, 1);
  assert.equal(document.querySelectorAll('.dimension-choice').length, 3);
  assert.equal(document.querySelectorAll('.dimension-recommended-badge svg').length, 1);
  assert.equal(document.querySelector('textarea').value, 'Draft pengguna');
  console.log('PASS: inline sequential questions, choices, custom answer, back, draft reload, chat isolation, explicit batch submission, failed send, readonly receipt and safe text.');
})().catch(error => {console.error(error); process.exit(1);});
