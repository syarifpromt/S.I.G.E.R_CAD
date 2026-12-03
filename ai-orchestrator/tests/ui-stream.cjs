const fs=require('fs'), vm=require('vm'), path=require('path');
const {parseHTML}=require('linkedom');
const root=path.resolve(__dirname,'..');
const assert=require('assert/strict');
const {window}=parseHTML(fs.readFileSync(path.join(root,'ui/index.html'),'utf8'));
window.HTMLElement.prototype.scrollTo=function(){};
Object.defineProperty(window.HTMLSelectElement.prototype,'value',{get(){return this.__value || this.querySelector('option')?.value || ''},set(v){this.__value=v}});
let chunks=[];
const context=vm.createContext({window,document:window.document,console,setTimeout,clearTimeout,setInterval,clearInterval,
requestAnimationFrame:f=>f(),localStorage:{getItem:()=>null,setItem:()=>{}},FormData,URL,AbortController,TextDecoder,TextEncoder,
fetch:async url=>url==='/api/chat/stream'?new Response(new ReadableStream({start(c){chunks.forEach(x=>c.enqueue(new TextEncoder().encode(x)));c.close()}})):
new Response(JSON.stringify({active_project_folder:'C:/audit',active_chat_id:'review',chats:[],sldprt_files:[],is_busy:false}))});
let source=fs.readFileSync(path.join(root,'ui/app.js'),'utf8');
source=source.slice(0,source.indexOf('  // Start app on DOM ready'))+'window.audit={state,el,sendMessage,renderMessages,createSseParser};})();';
vm.runInContext(source,context);
const r=window.audit;
async function run(name,parts){
r.renderMessages([]);r.state.activeProjectFolder='C:/audit';r.state.activeChatId='review';r.state.projectSessionReady=true;r.el.chatInput.value='Buat balok';chunks=parts;
await r.sendMessage();await new Promise(resolve=>setTimeout(resolve,5));
console.log(JSON.stringify({case:name,terminal_status:r.state.turnStatus,done_text_visible:window.document.body.textContent.includes('AUDIT_DONE_SENTINEL'),label:window.document.querySelector('.activity-status-label')?.textContent}));}
(async()=>{
const text='event: done\r\ndata: {"status":"completed","text":"AUDIT_DONE_SENTINEL"}\r\n\r\n';
for(let at=0;at<=text.length;at++){
  const events=[];
  const parser=r.createSseParser((type,data)=>events.push([type,JSON.parse(data)]));
  parser.push(text.slice(0,at));parser.push(text.slice(at));parser.push('',true);
  assert.equal(events.length,1,`split at ${at}`);assert.equal(events[0][0],'done');
}
await run('complete_event',[text]);assert.equal(r.state.turnStatus,'completed');
await run('crlf_split_between_chunks',['event: done\r','\ndata: {"status":"completed","text":"AUDIT_DONE_SENTINEL"}\r\n\r\n']);
assert.equal(r.state.turnStatus,'completed');
assert(window.document.body.textContent.includes('AUDIT_DONE_SENTINEL'));
await run('eof_without_done',['event: status\ndata: {"text":"Masih mengerjakan model"}\n\n']);
assert.equal(window.document.querySelector('.activity-status-label').textContent,'Perlu perhatian');
console.log('PASS: every CR/LF split, streaming final receipt, and incomplete EOF cannot become success.');
})().catch(e=>{console.error(e);process.exit(1)});
