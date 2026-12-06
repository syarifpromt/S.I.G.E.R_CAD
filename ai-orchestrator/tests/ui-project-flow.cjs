// Offline DOM tests. Requires linkedom on NODE_PATH; no browser or SOLIDWORKS calls.
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert/strict');
const {parseHTML} = require('linkedom');
const root = path.resolve(__dirname, '..');
const {window} = parseHTML(fs.readFileSync(path.join(root, 'ui/index.html'), 'utf8'));
window.HTMLElement.prototype.scrollTo = function() {};
Object.defineProperty(window.HTMLSelectElement.prototype, 'value', {
  get() { return this.__value || this.querySelector('option')?.value || ''; },
  set(value) { this.__value = value; },
});
let selectedFolder = 'C:/previous-project';
let freshHost = true;
const preferences = new Map();
let pickerSelection = null;
let pickerWait = Promise.resolve();
let pickCalls = 0;
let chatCreationWait = Promise.resolve();
const requests = [];
const submittedForms = [];
const feedback = {title:'Yang telah dikerjakan', documents:['Bracket <script>'],
  items:['Membulatkan tepi model.'], saved_path:'C:/chosen/Bracket.SLDPRT'};
const json = data => new Response(JSON.stringify(data), {headers:{'Content-Type':'application/json'}});
const context = vm.createContext({window, document:window.document,
  localStorage:{getItem:key=>preferences.get(key) ?? null,setItem:(key,value)=>preferences.set(key,value)}, console, setTimeout, clearTimeout, setInterval, clearInterval,
  requestAnimationFrame: callback=>callback(), FormData, URL, AbortController, TextDecoder, TextEncoder,
  fetch:async (url, options) => {
    requests.push(url);
    if (url === '/api/session/start') {
      const reset = freshHost;
      if (reset) selectedFolder = null;
      freshHost = false;
      return json({active_project_folder:selectedFolder,new_solidworks_session:reset});
    }
    if (url === '/api/folder/pick') { pickCalls++; await pickerWait; if(pickerSelection) selectedFolder = pickerSelection; return json({}); }
    if (url === '/api/chats') { await chatCreationWait; return json({id:'review',title:'Desain'}); }
    if (url === '/api/chat/stream') {
      submittedForms.push(options.body);
      return new Response(`event: done\ndata: ${JSON.stringify({status:'completed', text:'Model selesai.', completion_feedback:feedback})}\n\n`);
    }
    if (url === '/api/chats/review' || url === '/api/chats/older') return json({id:url.split('/').pop(), messages:[]});
    if (url === '/api/state') return json({active_project_folder:selectedFolder, active_project_name:'Chosen',
      active_chat_id:selectedFolder ? 'review':null, is_busy:false,
      chats:selectedFolder ? [{id:'review',title:'Desain'},{id:'older',title:'Sebelumnya'}]:[], sldprt_files:[]});
    throw new Error(`Unexpected request: ${url}`);
  },
});
let source = fs.readFileSync(path.join(root, 'ui/app.js'), 'utf8');
source = source.slice(0, source.indexOf('  // Start app on DOM ready')) +
  'window.review={state,el,initializeProjectSession,loadChatDetail,createNewChat,setupEventListeners,sendMessage,renderMessages,updateSendStopButton,renderNineRouterSettings,setSelectedThinkingLevel,setSelectedProvider,setSelectedTier};})();';
vm.runInContext(source, context);
const r = window.review;
const settle = () => new Promise(resolve => setTimeout(resolve, 20));
const event = (type, extras={}) => Object.assign(new window.Event(type, {bubbles:true,cancelable:true}), extras);
(async()=>{
  r.setupEventListeners();
  r.state.activeProjectFolder = selectedFolder;
  r.state.projectSessionPromise = r.initializeProjectSession();
  await r.state.projectSessionPromise;
  assert.equal(r.state.activeProjectFolder, null);
  assert.equal(r.state.activeChatId, null);
  assert.equal(r.el.chatInput.readOnly, true);
  assert(!requests.includes('/api/chats'));
  assert.equal(r.el.btnFolderPill.closest('.composer-card-wrapper') !== null, true);
  assert.equal(window.document.querySelector('.topbar #btn-folder-pill'), null);
  assert(r.el.folderPillLabel.classList.contains('visually-hidden'));

  let releasePicker;
  pickerWait = new Promise(resolve => { releasePicker = resolve; });
  const click = event('pointerdown');
  r.el.chatInput.dispatchEvent(click);
  r.el.chatInput.dispatchEvent(event('focus'));
  await settle();
  assert.equal(click.defaultPrevented, true);
  assert.equal(pickCalls, 1, 'focus and pointerdown must not open duplicate native dialogs');
  assert.equal(r.el.chatInput.readOnly, true);
  releasePicker(); await settle();
  assert.equal(r.state.activeProjectFolder, null);
  assert.equal(r.el.chatInput.readOnly, true);

  pickerWait = Promise.resolve();
  pickerSelection = 'C:/chosen';
  r.el.chatInput.dispatchEvent(event('keydown', {key:'a'}));
  await settle();
  assert.equal(r.state.activeProjectFolder, 'C:/chosen');
  assert.equal(r.el.chatInput.readOnly, false);
  assert(r.el.btnFolderPill.title.includes('C:/chosen'));
  assert(r.el.btnFolderPill.classList.contains('has-folder'));
  await r.loadChatDetail('older');
  const pickerCallsBeforeRefresh = pickCalls;
  r.state.activeChatId = null;
  await r.initializeProjectSession();
  await settle();
  assert.equal(r.state.activeProjectFolder, 'C:/chosen', 'panel refresh keeps selected folder');
  assert.equal(r.state.activeChatId, 'older', 'panel refresh restores the selected history chat');
  assert.equal(pickCalls, pickerCallsBeforeRefresh, 'refresh does not reopen folder picker');
  assert(!requests.includes('/api/chats'), 'refresh does not create a chat');
  r.el.chatInput.value = 'Buat bracket';
  assert.equal(await r.sendMessage(), true);
  assert.equal(window.document.querySelectorAll('.completion-feedback').length, 1);
  assert(window.document.querySelector('.completion-feedback').textContent.includes('Membulatkan tepi model.'));
  assert.equal(window.document.querySelector('.completion-feedback script'), null);

  r.renderMessages([{role:'assistant',text:'Selesai.',tool_events:[{event:'turn_summary',data:{status:'completed',completion_feedback:feedback}}]}]);
  assert.equal(window.document.querySelectorAll('.completion-feedback').length, 1);
  assert(window.document.querySelector('.completion-output').textContent.includes('C:/chosen/Bracket.SLDPRT'));
  r.renderMessages([{role:'assistant',text:'Belum selesai.',tool_events:[{event:'turn_summary',data:{status:'error',completion_feedback:feedback}}]}]);
  assert.equal(window.document.querySelector('.completion-feedback'), null);

  r.state.activeProjectFolder = null;
  pickerSelection = null;
  const sentBefore = requests.filter(url=>url === '/api/chat/stream').length;
  assert.equal(await r.sendMessage(), false);
  assert.equal(requests.filter(url=>url === '/api/chat/stream').length, sentBefore);
  r.renderMessages([{role:'assistant',text:'Pertanyaan lama',tool_events:[{event:'clarification',data:{questions:[{id:'old',question:'Ukuran?'}]}}]}]);
  assert.equal(window.document.querySelector('.clarification-card'), null, 'old questions cannot render interactive cards');
  r.state.activeProjectFolder = 'C:/chosen';
  r.state.projectSessionReady = true;
  r.state.activeChatId = 'review';
  for (const flag of ['isGenerating', 'serverBusy']) {
    r.state[flag] = true;
    r.updateSendStopButton();
    assert.equal(r.el.thinkingSliderTrack.classList.contains('is-disabled'), true, 'thinking slider disabled while busy');
    assert(r.el.thinkingStops.every(btn => btn.disabled === true), 'thinking stops disabled while busy');
    assert(r.el.thinkingLabelBtns.every(btn => btn.disabled === true), 'thinking labels disabled while busy');
    const before = requests.length;
    const originalChat = r.state.activeChatId;
    assert.equal(await r.createNewChat(), null);
    await r.loadChatDetail('older');
    assert.equal(requests.length, before, 'busy CAD must not switch or create chats');
    assert.equal(r.state.activeChatId, originalChat);
    assert.equal(r.el.btnNewChat.disabled, true);
    r.state[flag] = false;
  }
  r.state.activeChatId = null;
  r.el.chatInput.value = 'Buat pelat';
  let finishCreation;
  chatCreationWait = new Promise(resolve => { finishCreation = resolve; });
  const beforeCreate = requests.filter(url=>url === '/api/chats').length;
  const beforeSend = submittedForms.length;
  const firstSend = r.sendMessage();
  assert.equal(await r.sendMessage(), false);
  finishCreation();
  assert.equal(await firstSend, true);
  assert.equal(requests.filter(url=>url === '/api/chats').length, beforeCreate + 1);
  assert.equal(submittedForms.length, beforeSend + 1, 'double-send during chat creation starts exactly one turn');

  // Verify 4 curated models and draggable Low/Medium/High thinking slider inside #model-popover
  assert.equal(window.document.getElementById('thinking-level-bar'), null, 'outside thinking action bar must be removed');
  assert(r.el.thinkingSliderTrack && r.el.thinkingSliderTrack.closest('#model-popover'), 'thinking slider lives inside #model-popover');

  r.renderNineRouterSettings();
  const nrOptions = Array.from(r.el.ninerouterModelSelect.querySelectorAll('option')).map(o => ({value:o.value, label:o.textContent}));
  assert(nrOptions.some(o => o.value === 'ag/gemini-4-hydrogen' && o.label === 'Antigravity (Hydrogen)'));
  assert(nrOptions.some(o => o.value === 'gemini/gemini-4-hydrogen' && o.label === 'Gemini (Hydrogen)'));
  assert(nrOptions.some(o => o.value === 'gemini/gemini-3.8-flash' && o.label === 'Gemini (3.8 Flash)'));
  assert(nrOptions.some(o => o.value === 'cx/gpt-6-luna' && o.label === 'GPT (6-Luna)'));

  const highLabelBtn = window.document.querySelector('.thinking-label-btn[data-thinking="high"]');
  const lowStopBtn = window.document.querySelector('.thinking-stop[data-thinking="low"]');
  assert(highLabelBtn && lowStopBtn, 'thinking slider stops and labels exist');
  highLabelBtn.dispatchEvent(event('click'));
  assert.equal(r.state.selectedThinkingLevel, 'high');
  assert.equal(r.el.thinkingSliderTrack.getAttribute('aria-valuetext'), 'High');
  assert.equal(r.el.thinkingSliderThumb.style.left, '100%');
  assert.equal(preferences.get('siger_thinking_level'), 'high');

  r.el.ninerouterModelSelect.value = 'ag/gemini-4-hydrogen';
  r.el.ninerouterModelSelect.dispatchEvent(event('change'));
  assert.equal(r.el.triggerTierLabel.textContent, 'AG Hydrogen · High');

  r.el.chatInput.value = 'Uji thinking high';
  assert.equal(await r.sendMessage(), true);
  const lastForm = submittedForms[submittedForms.length - 1];
  assert.equal(lastForm.get('thinking_level'), 'high');
  assert.equal(lastForm.get('model'), 'ag/gemini-4-hydrogen');

  // Verify pointer drag mechanics on #thinking-slider-track
  r.el.thinkingTrackRail.getBoundingClientRect = () => ({ left: 0, width: 200, top: 0, height: 4 });
  r.el.thinkingSliderTrack.dispatchEvent(event('pointerdown', { button: 0, pointerType: 'mouse', clientX: 180, pointerId: 1 }));
  r.el.thinkingSliderTrack.dispatchEvent(event('pointermove', { clientX: 20 }));
  assert.equal(r.state.selectedThinkingLevel, 'low');
  assert.equal(r.el.thinkingSliderThumb.style.left, '10%');
  r.el.thinkingSliderTrack.dispatchEvent(event('pointerup', { clientX: 10 }));
  assert.equal(r.state.selectedThinkingLevel, 'low');
  assert.equal(r.el.thinkingSliderThumb.style.left, '0%');
  assert.equal(r.el.triggerTierLabel.textContent, 'AG Hydrogen · Low');

  // Verify keyboard navigation on #thinking-slider-track
  r.el.thinkingSliderTrack.dispatchEvent(event('keydown', { key: 'ArrowRight' }));
  assert.equal(r.state.selectedThinkingLevel, 'medium');
  assert.equal(r.el.triggerTierLabel.textContent, 'AG Hydrogen · Med');

  // Verify Gemini provider hides 3-stop thinking slider and does NOT override Gemini 4-stop tier
  r.setSelectedProvider('gemini');
  r.setSelectedTier('ultra_high');
  assert.equal(r.el.thinkingSliderSection.hidden, true);
  assert.equal(r.el.triggerTierLabel.textContent, 'Maks.');
  r.el.chatInput.value = 'Uji gemini maksimal murni';
  assert.equal(await r.sendMessage(), true);
  const geminiForm = submittedForms[submittedForms.length - 1];
  assert.equal(geminiForm.get('provider'), 'gemini');
  assert.equal(geminiForm.get('tier'), 'ultra_high');
  assert.equal(geminiForm.get('thinking_level'), null, 'Gemini must not have its 4-stop tier overridden by thinking_level');

  console.log('PASS: new host reset, refresh preserves folder/chat, icon placement, mandatory folder, cancellation, single dialog, typing unlock, no implicit chat/stream, live/history feedback, escaped text.');
})().catch(error=>{console.error(error);process.exit(1);});
