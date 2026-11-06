const $ = id => document.getElementById(id);
let state = null, selected = null, busy = false, controlPending = null, detailKey = null;
const reviewStates = new Set(['human_review','draft_uncertain','send_uncertain','send_pending','draft_pending']);
const label = value => (value || 'unknown').replaceAll('_',' ');
const money = n => n == null ? 'Unknown' : '$' + Number(n).toFixed(4);
const confidence = n => n == null ? '—' : Math.round(n * 100) + '%';
const date = n => n ? new Date(n).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'}) : '';
function el(tag, cls, text) { const node = document.createElement(tag); if(cls) node.className = cls; if(text != null) node.textContent = text; return node; }
function needsReview(item) { return reviewStates.has(item.status) && !item.handled; }
async function action(path, body) {
  const response = await fetch(path, {method:'POST', headers:{'Content-Type':'application/json','X-Control-Token':document.querySelector('meta[name="control-token"]').content}, body:JSON.stringify(body)});
  const data = await response.json(); if(!response.ok) throw new Error(data.error || 'Action failed'); await refresh();
}
function render() {
  const agent = state.agent, items = state.messages, rules = state.rules;
  $('status').textContent = agent.paused ? 'Paused' : label(agent.status);
  $('status').className = 'status' + (agent.paused ? ' paused' : agent.last_error ? ' error' : '');
  $('pause').disabled = !!controlPending; $('pause').textContent = controlPending ? (controlPending === 'pause' ? 'Pausing…' : 'Resuming…') : agent.paused ? 'Resume agent' : 'Pause agent';
  $('mode').textContent = agent.mode === 'send' ? 'Automatic replies · checking every ' + agent.interval_seconds + 's' : 'Draft mode · checking every ' + agent.interval_seconds + 's';
  $('last-poll').textContent = agent.last_poll ? 'Last inbox check ' + date(agent.last_poll) : 'Waiting for the first inbox check';
  $('agent-error').hidden = !agent.last_error; $('agent-error').textContent = agent.last_error ? label(agent.last_error) : '';
  $('sent').textContent = items.filter(i=>i.status === 'sent').length;
  $('review').textContent = items.filter(needsReview).length;
  $('processing').textContent = items.filter(i=>['processing','send_pending','draft_pending','paused'].includes(i.status)).length;
  let known = 0, unknown = 0; for(const i of items) { const p=i.pipeline; if(p) {known+=p.known_cost_usd || 0;if(p.cost_usd==null) unknown++;} }
  $('cost').textContent = money(known); $('cost-note').textContent = unknown ? unknown + ' emails with incomplete cost' : '';
  $('thresholds').textContent = 'Extraction ≥ ' + confidence(rules.extraction) + '  ·  Verification ≥ ' + confidence(rules.verification) + '  ·  Refunds ≤ $' + (rules.refund_limit_usd || '20.00') + ' USD';
  $('models').textContent = 'Fast: ' + state.models.fast + '  /  Frontier: ' + state.models.frontier + '  /  Verify: ' + state.models.verify;
  const filter = $('filter').value;
  const visible = items.filter(i=>filter==='review'?needsReview(i):filter==='sent'?i.status==='sent':true);
  const list=$('messages');list.replaceChildren();
  if(!visible.length) list.append(el('div','empty',filter==='all'?'Waiting for a new demo email. Use a subject starting with nordstar.':'No conversations in this view.'));
  for(const item of visible) {
    const row=el('button','row' + (selected===item.message_id?' active':''));
    const top=el('div','row-top');top.append(el('span','sender',item.sender || item.pipeline?.email?.sender || item.message_id));
    top.append(el('span','badge ' + (item.handled?'handled':item.status),item.handled?'Handled':label(item.status)));
    const lower=el('div','row-top');lower.append(el('span','subject',item.subject || item.pipeline?.email?.subject || 'Processing email…'),el('span','time',date(item.created_at)));
    row.append(top,lower);row.onclick=()=>{selected=item.message_id;render();};list.append(row);
  }
  const item=items.find(i=>i.message_id===selected);if(item) renderDetail(item);
  $('sync').textContent='Updated ' + new Date().toLocaleTimeString();
}
function renderDetail(item) {
  const box=$('detail');const key=item.mailbox+':'+item.message_id;
  const opened=detailKey===key?new Set([...box.querySelectorAll('details[open] summary')].map(n=>n.textContent)):new Set();detailKey=key;
  box.replaceChildren();const p=item.pipeline, x=p?.extraction, v=p?.verification;
  box.append(el('span','badge ' + item.status,label(item.status)),el('h2','detail-title',item.subject || p?.email?.subject || 'Message details'),el('div','detail-from',item.sender || p?.email?.sender || item.mailbox));
  if(item.reasons?.length) box.append(el('div','decision',item.reasons.map(label).join(' · ')));
  const metrics=el('div','detail-metrics');for(const [name,value] of [['Extraction',confidence(x?.confidence)],['Verification',confidence(v?.confidence)],['Model cost',money(p?.cost_usd)],['Time',p ? (p.latency_ms/1000).toFixed(1)+'s':'—']]) { const node=el('span','',name);node.append(el('strong','',value));metrics.append(node); }box.append(metrics);
  if(p?.reply || p?.draft) box.append(el('div','detail-label',item.status==='sent'?'REPLY SENT':item.status==='draft_created'?'GMAIL DRAFT':'BLOCKED / PREPARED REPLY'),el('div','reply',p.reply || p.draft));
  if(item.handoff) box.append(el('div','detail-label','HUMAN NEXT STEP'),el('p','',item.handoff.next_step));
  if(p?.policy_decision) box.append(el('div','detail-label','BUSINESS RULE'),el('pre','',JSON.stringify(p.policy_decision,null,2)));
  if(x) box.append(el('div','detail-label','EXTRACTED DETAILS'),el('pre','',JSON.stringify(Object.fromEntries(Object.entries(x).filter(([k])=>k!=='evidence')),null,2)));
  if(p?.email?.body) {const d=el('details');d.append(el('summary','','Original customer email'),el('pre','',p.email.body));box.append(d);}
  if(p?.retrieved_facts?.length) {const d=el('details');d.append(el('summary','','Source evidence'),el('pre','',JSON.stringify(p.retrieved_facts,null,2)));box.append(d);}
  const actions=el('div','actions');if(item.thread_id) {const link=el('a','','Open in Gmail ↗');link.href='https://mail.google.com/mail/?authuser='+encodeURIComponent(item.mailbox)+'#all/'+encodeURIComponent(item.thread_id);link.target='_blank';link.rel='noopener noreferrer';actions.append(link);}
  if(needsReview(item)) {const button=el('button','','Mark handled');button.onclick=async()=>{button.disabled=true;try{await action('/api/handled',{mailbox:item.mailbox,message_id:item.message_id});}catch(e){alert(e.message);button.disabled=false;}};actions.append(button);}
  if(item.handled) actions.append(el('span','subtle','Handled ' + date(item.handled_at)));box.append(actions);
  for(const d of box.querySelectorAll('details')) d.open=opened.has(d.querySelector('summary').textContent);
}
async function refresh() {if(busy)return;busy=true;try{const response=await fetch('/api/state');if(!response.ok)throw new Error('Dashboard unavailable');state=await response.json();render();}catch(e){$('sync').textContent='Connection lost; retrying…';}finally{busy=false;}}
$('pause').onclick=async()=>{if(!state||controlPending)return;controlPending=state.agent.paused?'resume':'pause';render();try{await action('/api/control',{action:controlPending});}catch(e){alert(e.message);}finally{controlPending=null;render();}};
$('filter').onchange=()=>state&&render();refresh();setInterval(refresh,2000);
