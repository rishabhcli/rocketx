// All dynamic HTML is escaped at the rendering boundary. Icons are local paths.
const paths = {
  pulse:'M2 12h5l3-9 4 18 3-9h5',
  signal:'M4 19v-3m5 3v-7m5 7V8m5 11V4',
  clock:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 7v5l3 2',
  expand:'M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5',
  shrink:'M9 4v5H4m16 0h-5V4m0 16v-5h5M4 15h5v5',
  satellite:'M9 10l5-5 5 5-5 5zM11 7 7 3 4 6l4 4m9 3 4 4-3 3-4-4m3-9 4-4M3 13a8 8 0 0 0 8 8m-4-8a4 4 0 0 0 4 4',
  out:'M6 18 18 6M7 6h11v11',
  heart:'M3 10C1 4 9 1 12 7c3-6 11-3 9 3M4 15l8 6 8-6M2 12h6l2-3 3 6 2-3h7',
  fuel:'M3 21h11M5 21V4q0-1 1-1h6q1 0 1 1v17M5 10h8m0 3h2q2 0 2 2v2a2 2 0 1 0 4 0V8l-4-4m4 6h-2V6',
  battery:'M4 6h13q2 0 2 2v8q0 2-2 2H4q-2 0-2-2V8q0-2 2-2M22 10v4M6 10v4m4-4v4m4-4v4',
  trend:'M2 17l7-7 5 5 8-10M15 5h7v7',
  wallet:'M20 8V6q0-2-2-2H5a2 2 0 0 0 0 4h16v12H5q-2 0-2-2V6m18 6h-5v4h5',
  right:'m9 6 6 6-6 6', left:'m15 6-6 6 6 6',
  rocket:'M8 10Q13 2 21 3q1 8-7 13l-6-6ZM8 10l-5 1 4-5 5 .1M14 16l-1 5 5-4-.1-5M4 16l-2 6 6-2m7-11h.1',
  grid:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  radio:'M9.5 12a2.5 2.5 0 1 0 5 0 2.5 2.5 0 1 0-5 0M7 7a7 7 0 0 0 0 10m10-10a7 7 0 0 1 0 10M4 4a11 11 0 0 0 0 16M20 4a11 11 0 0 1 0 16',
  cpu:'M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3m-6 14v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3',
  refresh:'M20 10a8 8 0 0 0-14-3L3 10m0-6v6h6M4 14a8 8 0 0 0 14 3l3-3m0 6v-6h-6',
  close:'M6 6l12 12M6 18 18 6',
  shield:'M12 2 4 5v6q0 7 8 11 8-4 8-11V5ZM9 12l2 2 4-5',
  target:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0M12 12h.1',
  check:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M8 12l3 3 5-6',
  layers:'M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5',
  code:'M8 6l-6 6 6 6M16 6l6 6-6 6M14 4l-4 16',
};
const icon = name => `<svg data-icon="${name}" class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[name]}"/></svg>`;
for (const el of document.querySelectorAll('[data-icon]')) {
  if (el.tagName === 'BUTTON') el.innerHTML = icon(el.dataset.icon);
  else el.outerHTML = icon(el.dataset.icon);
}

const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, ch =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const html = (id, markup) => {
  const el = $(id);
  if (el._markup === markup) return;
  const focus = el.contains(document.activeElement) ? [...el.children].indexOf(document.activeElement) : -1;
  el.innerHTML = markup;
  el._markup = markup;
  if (focus >= 0) el.children[focus]?.focus({preventScroll:true});
};
const label = (id, value, tone = '') => {
  const el = $(id);
  el.classList.remove('good','warn','bad','info');
  if (tone) el.classList.add(tone);
  el.textContent = value;
};
const num = (v, decimals = 0) => v == null ? '—' : Number(v).toLocaleString('en-US',{maximumFractionDigits:decimals});
const usd = (v, decimals = 0) => v == null ? '—' : (v < 0 ? '−$' : '$') + num(Math.abs(v), decimals);
const compact = v => v.toLocaleString('en-US',{notation:'compact',maximumFractionDigits:2});
const amount = n => n == null ? '—' : Math.abs(n) >= (innerWidth <= 620 ? 10000 : 1e9)
  ? (n < 0 ? '−$' : '$') + compact(Math.abs(n)) : usd(n);
const pct = x => x == null ? '—' : num(x*100,1)+'%';
const pretty = s => String(s ?? '—').replaceAll('_',' ').toLowerCase().replace(/^./,c=>c.toUpperCase())
  .replace(/\b(ok|rfp|sso|hitl|go|leo)\b/g,word=>word.toUpperCase());
const badge = (value, tone='') => `<span class="badge ${tone}">${esc(value)}</span>`;
const tone = s => {
  switch (String(s).toLowerCase()) {
    case 'go': case 'passed': case 'pass': case 'confirmed': case 'hit': case 'complete': case 'operating':
    case 'released': case 'locked': case 'within_tolerance': case 'done': case 'operational': return 'good';
    case 'rejected': case 'failed': case 'lost': case 'fail': case 'no_go': case 'defaulted': case 'miss':
    case 'partial': case 'blocked': case 'error': case 'critical': return 'bad';
    case 'warn': case 'warning': case 'hold': case 'parked': case 'pending': case 'awaiting_weather': return 'warn';
    default: return 'info';
  }
};
const data = {status:null, economy:null, ops:null};
const feeds = {
  status: {get: options => fetch('status', options), interval:2000},
  economy: {get: options => fetch('economy', options), interval:1000},
  ops: {get: options => fetch('ops', options), interval:2000},
};
const stale = name => {
  const f = feeds[name];
  return f.failed || (f.received != null && Date.now()-f.received > f.interval+5000);
};
const behind = tick => tick != null && data.status?.last_tick - tick > 10;
const hasPackets = () => data.status?.last_packet_age_s >= 0;
function packetAge(seconds) {
  if (seconds < 60) return seconds.toFixed(1)+' s';
  if (seconds < 3600) return Math.floor(seconds/60)+' min';
  if (seconds < 86400) return Math.floor(seconds/3600)+' h';
  return Math.floor(seconds/86400)+' d';
}
const utc = time => new Date(time).toISOString().slice(11,19);
const localEvents = [];
let range = 300, list = 'missions', pointer = null;
const pages = {ops:0, activity:0, detail:0};

function renderStream() {
  const s = data.status, lease = s?.lease;
  const halted = s?.policy.halt || data.economy?.money.halt;
  const offline = Object.keys(feeds).filter(stale);
  let state = 'Connecting', color = '';
  if (halted) [state,color] = ['Halted','bad'];
  else if (stale('status')) [state,color] = ['Offline','bad'];
  else if (s && !hasPackets()) [state,color] = ['Standby',''];
  else if (s && !s.healthy) [state,color] = [s.last_packet_age_s >= 10 ? 'Stale' : 'Unhealthy','warn'];
  else if (offline.length) [state,color] = ['Partial','warn'];
  else if (s) [state,color] = ['Live','good'];
  $('connection').className = 'badge '+color;
  if ($('health').textContent !== state) $('health').textContent = state;
  label('tick',hasPackets() ? num(s.last_tick) : '—');
  label('age',hasPackets() && !stale('status') ? packetAge(s.last_packet_age_s) : '—',
    s?.last_packet_age_s >= 10 ? 'warn' : '');
  label('seq',hasPackets() ? s.stream_epoch+':'+s.last_seq : '—');
  label('lease',lease?.holder ? (lease.expires_in_s > 0 ? 'Held · '+num(lease.expires_in_s)+' s' : 'Expired') : 'None',
    lease?.holder && !lease.expires_in_s ? 'bad' : '');
  label('cost',usd(s?.swarm.usd_total,2));
  const old = behind(data.economy?.tick) || s?.last_packet_age_s >= 10;
  const received = Object.values(feeds).map(f=>f.received || 0);
  const message = offline.length ? offline.map(pretty).join(', ')+' offline' :
    old ? 'Telemetry stale' : received.includes(0) ? 'Syncing feeds' :
      'Synced '+utc(Math.max(...received))+' UTC';
  label('sync',message,offline.length ? 'bad' : old ? 'warn' : '');
  for (const id of ['value-panel','finance','fleet']) $(id).dataset.stale = !!(stale('economy') || old);
  $('systems').dataset.stale = !!stale('status');
  $('operations').dataset.stale = !!stale(list === 'missions' ? 'status' : 'ops');
}

function renderFinance() {
  const e = data.economy;
  const m = e?.tick == null ? {} : e.money;
  const totals = e?.resources.totals, assets = e?.resources.fleet || [];
  const health = assets.filter(a=>a.health != null).map(a=>a.health);
  const seen = assets.length > 0;
  html('fleet-count',totals ? `${num(totals.alive)} <small>/ ${num(totals.assemblies)}</small>` : '—');
  const metric = (v,unit) => seen ? `${v>=100000 ? compact(v) : num(v,1)} <small>${unit}</small>` : '—';
  html('fuel',metric(totals?.fuel_t,'t'));
  html('battery',metric(totals?.battery_kwh,'kWh'));
  label('avg-health',health.length ? pct(health.reduce((a,b)=>a+b,0)/health.length) : '—');
  const aged = assets.filter(a=>behind(a.as_of_tick)).length;
  const faults = totals?.faults;
  label('faults',aged ? aged+' stale' : !seen ? 'Awaiting telemetry' : faults === 0 ? 'No faults' :
    faults+' fault'+(faults===1?'':'s'), aged ? 'warn' : seen ? faults ? 'bad' : 'good' : '');
  $('faults').insertAdjacentHTML('afterbegin','<i class="dot"></i>');
  $('fleet').classList.toggle('stale',aged>0);
  const old = (m.nev_stale || behind(m.nev_as_of_tick)) && m.nev_usd != null;
  label('nev',amount(m.nev_usd));
  $('nev').classList.toggle('stale',!!old);
  const change = m.nev_change_usd;
  const changeText = m.nev_change_pct == null ? '' : ' ('+num(m.nev_change_pct,1)+'%)';
  html('delta', old ? `<span class="warn">Stale · tick ${num(m.nev_as_of_tick)}</span>` :
    change == null ? 'Waiting for NEV samples' :
    `<span class="${change<0?'bad':'good'}">${change>0?'+':''}${amount(change)}${changeText}</span><span class="context"> since start</span>`);
  label('free',amount(m.free_cash_usd),m.free_cash_usd < 0 ? 'bad' : '');
  label('cash',amount(m.cash_usd));
  const rates = Object.values(e?.revenue.per_tick_by_lane || {});
  const rate = rates.length ? rates.reduce((a,b)=>a+b,0) : null;
  label('rev',rate == null ? '—' : Math.abs(rate)<1000 ? usd(rate,2) : amount(rate),rate>0?'good':rate<0?'bad':'');
  const runway = m.runway_ticks_to_reserve;
  label('runway',runway != null ? (runway>=100000 ? compact(runway) : num(runway))+' ticks' : m.net_burn_per_tick_usd != null && m.net_burn_per_tick_usd<=0 ?
    'No burn' : '—',runway!=null && runway<600 ? 'warn' : '');
  label('orders',e ? num(e.desk.open_orders)+' open' : '—');
  renderChart();
}

// Both lines use the same tick and dollar scales. Never interpolate unknown observations.
function renderChart() {
  const {width,height} = $('plot').getBoundingClientRect();
  if (!width || !height) return;
  const series = data.economy?.series || {nev:[],cash:[]};
  const end = Math.max(series.nev.at(-1)?.[0] ?? 0,series.cash.at(-1)?.[0] ?? 0);
  const lines = [series.nev,series.cash].map(line=>line.filter(([t])=>t>end-range));
  const all = lines.flat(), vals = all.map(p=>p[1]);
  const start = Math.min(end-1,...all.map(p=>p[0]));
  const min = Math.min(...vals), max = Math.max(...vals);
  const pad = (max-min)*.12 || Math.max(1,Math.abs(max)*.02);
  const top = max+pad, bottom = min-pad;
  const small = width < 225 || height < 65;
  const showFull = max-min < Math.abs(max)*.025;
  const left = small || !vals.length ? 2 : showFull ? 83 : 57, right = width-5;
  const x = t => left+(right-left)*(t-start)/(end-start);
  const y = v => 5+(height-10)*(top-v)/(top-bottom);
  let svg = '<defs><linearGradient id="area" x2="0" y2="1"><stop stop-color="#538ffd" stop-opacity=".31"/><stop offset="1" stop-color="#538ffd" stop-opacity="0"/></linearGradient></defs>';
  const intervals = height>125 ? 4 : 2;
  for (let i=0;i<=intervals;i++) {
    const cy = 5+(height-10)*i/intervals;
    svg += `<path d="M${left} ${cy}H${right}" stroke="#2c3647" stroke-dasharray="3 4"/>`;
    if (!small && vals.length) {
      const v = top-(top-bottom)*i/intervals;
      const tickLabel = showFull ? usd(v,max-min<5 ? 2:0) : (v<0?'−$':'$')+compact(Math.abs(v));
      svg += `<text x="0" y="${cy}" dy=".35em" fill="currentColor">${tickLabel}</text>`;
    }
  }
  const muted = data.economy?.money.nev_stale || behind(data.economy?.money.nev_as_of_tick);
  const colors = [muted?'#8491a5':'#78adff','#4fdcb1'];
  lines.forEach((pts,i)=>{
    if (!pts.length) return;
    const curve = 'M'+pts.map(([t,v])=>x(t).toFixed(1)+','+y(v).toFixed(1)).join('L');
    const [tick,last] = pts.at(-1);
    if (!i) svg += `<path d="${curve}V${height}H${x(pts[0][0])}Z" fill="url(#area)"/>`;
    svg += `<path d="${curve}" fill="none" stroke="${colors[i]}" stroke-width="2" stroke-linejoin="round"/>
      <circle cx="${x(tick)}" cy="${y(last)}" r="3.4" fill="${colors[i]}" stroke="#11161f"/>`;
  });
  const tip = $('tooltip');
  tip.hidden = pointer == null || !vals.length;
  if (!vals.length) svg += `<text x="50%" y="50%" dy=".35em" text-anchor="middle" fill="currentColor" stroke="#11161f" stroke-width="8" paint-order="stroke">No history yet</text>`;
  if (!tip.hidden) {
    const nearest = all.reduce((a,b)=>Math.abs(x(a[0])-pointer)<Math.abs(x(b[0])-pointer)?a:b)[0];
    svg += `<path d="M${x(nearest)} 0V${height}" stroke="#98abc6" stroke-dasharray="3 4"/>`;
    tip.style[pointer>width/2?'left':'right']='0';
    tip.style[pointer>width/2?'right':'left']='auto';
    html('tooltip','Tick '+num(nearest)+lines.map((pts,i)=>{
      const pt = pts.find(([t])=>t===nearest);
      return pt ? `<br>${i?'Cash':'NEV'} ${usd(pt[1],2)}` : '';
    }).join(''));
  }
  html('plot',svg);
}
$('range').onclick = event => {
  if (!event.target.dataset.range) return;
  range = Number(event.target.dataset.range);
  for (const button of $('range').children) button.setAttribute('aria-pressed',button===event.target);
  renderChart();
};
$('chart').onpointermove = event => {pointer=event.clientX-$('chart').getBoundingClientRect().left; renderChart()};
$('chart').onpointerleave = () => {pointer=null; renderChart()};

const workflows = {
  launch_mission:['PLANNED','BUILT','FUELED','UPLOADED','PROGRAM_BOUND','AWAITING_WEATHER','LAUNCHED','IN_TRANSIT','ARRIVED','DEPLOYED','OPERATING'],
  qualify_program:['DRAFT','LINT_OK','TWIN_OK','SWEEP_OK','REVIEW_OK','HITL_OK','CALIBRATION_PENDING','RELEASED']
};
function progress(m) {
  const steps = workflows[m.workflow];
  if (!steps) return '';
  const at = m.state==='COMPLETE' ? steps.length-1 : steps.indexOf(m.state);
  if (at<0) return '';
  return `<span class="steps" aria-label="Stage ${at+1} of ${steps.length}">`+steps.map((_,i)=>
    `<i class="${at===steps.length-1?'complete':i<=at?'reached':''}"></i>`).join('')+'</span>';
}
function renderPager(key, pageCount) {
  pages[key] = Math.max(0,Math.min(pages[key],pageCount-1));
  const p = pages[key];
  const button = (delta,title,path,disabled) =>
    `<button data-page="${key}" data-step="${delta}" aria-label="${title} ${key} page" ${disabled?'disabled':''}>${icon(path)}</button>`;
  html(key+'-pages',pageCount<=1 ? '' : `<span>${p+1} / ${pageCount}</span>`+
    button(-1,'Previous','left',!p)+button(1,'Next','right',p===pageCount-1));
}
function renderList(el,key,rows,renderRow,emptyState) {
  if (!$(el).clientHeight) return;
  const minHeight = innerHeight<570 ? 42 : innerHeight<760 ? 50 : innerWidth>1500 ? 69 : 58;
  const size = Math.max(1, Math.floor($(el).clientHeight/minHeight));
  renderPager(key,Math.ceil(rows.length/size));
  const from = pages[key]*size;
  html(el,rows.length ? rows.slice(from,from+size).map(renderRow).join('') : emptyState);
}
function renderOperations() {
  const s = data.status, o = data.ops;
  const pending = o?.approvals.length ?? s?.policy.pending_approvals;
  label('pending',pending || '');
  html('active',badge(num(s?.active_workflows)+' active',s?.active_workflows?'info':''));
  const items = list==='missions' ? s?.missions : o?.[list];
  const emptyText = {
    missions:['rocket','No missions yet','Mission progress will appear here.'],
    approvals:['shield','No pending approvals','New requests appear in deadline order.'],
    stands:['check','No test runs yet','Stand results and costs will appear here.'],
    trace:['layers','No batches yet','Follow each forecast through to its receipt.']
  }[list];
  const row = r => {
    let id, title, sub, state, meter='';
    switch (list) {
      case 'missions':
        id=title=r.mission_id; sub=pretty(r.workflow)+' · Tick '+num(r.state_since_tick);
        state=r.state; meter=progress(r); break;
      case 'stands':
        id=r.stand_run_id; title=pretty(r.scenario || r.label || r.kind);
        sub=id+' · '+usd(r.cost_usd)+' · Tick '+num(r.created_tick);
        state=r.passed==null ? r.status : r.passed ? 'pass':'fail'; break;
      case 'trace':
        id=r.batch_id; title=pretty(r.step)+' · '+(r.mission_id || id);
        sub=r.receipts_ok+'/'+r.receipts_total+' receipts OK · '+(r.receipt_ref || 'No receipt');
        state=r.status; break;
      case 'approvals':
        id=r.approval_id; title=r.summary; sub=id+' · Due by tick '+num(r.deadline_tick);
        state='pending'; break;
    }
    return `<button class="entry" data-detail="${list}" data-id="${esc(id)}">
      <span class="stack"><span class="cut">${esc(title)}</span><span class="sub cut">${esc(sub)}</span></span>
      ${meter}${badge(pretty(state),tone(state))}${icon('right')}</button>`;
  };
  renderList('records','ops',items || [],row,`<div class="empty">${icon(emptyText[0])}
    <strong>${!items?'Awaiting feed':emptyText[1]}</strong>${items?emptyText[2]:''}</div>`);
}

function renderActivity() {
  const s = data.status, o = data.ops, events = [];
  function add(tick, path, title, sub, topic, id, color) {
    events.push({tick,path,title,sub,topic,id,color});
  }
  s?.narrator.forEach(n=>add(n.tick,'radio',n.caption,'Narrator','narrator',n.tick+' '+n.caption,tone(n.severity)));
  const poll = s?.go_poll.latest;
  if (poll) add(poll.tick,'target','Launch poll · '+pretty(poll.decision),poll.mission_id,'poll','',tone(poll.decision));
  for (const m of s?.missions || []) add(m.state_since_tick,'rocket',m.mission_id+' · '+pretty(m.state),
    pretty(m.workflow),'missions',m.mission_id,tone(m.state));
  for (const b of o?.trace || []) if (b.sent_tick!=null) add(b.sent_tick,'layers',pretty(b.step)+' · '+pretty(b.status),
    b.mission_id || b.batch_id,'trace',b.batch_id,tone(b.status));
  for (const q of s?.called_shots.latest || []) add(q.graded_tick ?? q.made_tick,'target',
    pretty(q.kind)+' · '+pretty(q.status),q.prediction_id,'shots',q.prediction_id,tone(q.status));
  for (const r of o?.stands || []) add(r.created_tick,'check',pretty(r.scenario || r.kind)+' · '+pretty(r.status),
    r.stand_run_id,'stands',r.stand_run_id,r.passed==null?'warn':r.passed?'good':'bad');
  events.sort((a,b)=>b.tick-a.tick);
  if (!events.length) events.push(...localEvents);
  renderList('events','activity',events,ev=>
    `<button class="entry" data-detail="${ev.topic}" data-id="${esc(ev.id)}">
      <span class="event-icon ${ev.color}">${icon(ev.path)}</span>
      <span class="stack"><span class="cut">${esc(ev.title)}</span>
      <span class="sub cut">${ev.tick==null?'':'Tick '+num(ev.tick)+' · '}${esc(ev.sub)}</span></span></button>`,'');
}

function renderSystems() {
  const s = data.status, poll = s?.go_poll.latest, p = s?.policy, shots = s?.called_shots;
  const q = s?.qualification[0], k = s?.chaos.last, a = s?.swarm;
  const calibrationAlert = s?.calibration.verdict === 'out_of_tolerance' || s?.calibration.violations.length;
  const check = (path, topic, text, status, color) =>
    `<button data-detail="${topic}">${icon(path)}${text}${badge(s ? status : '—',color)}${icon('right')}</button>`;
  const policy = p?.halt ? 'Halted' : p?.violations_executed ? p.violations_executed+' executed' :
    p?.pending_approvals ? p.pending_approvals+' pending' : 'Clear';
  html('checks',
    check('radio','poll','GO / NO-GO',poll ? poll.decision.replace('_','-').toUpperCase() : 'No poll',poll?tone(poll.decision):'')+
    check('check','qualification','Qualification',calibrationAlert?'Check calibration':q ? q.passed?'Passed':'Failed' : 'No runs',
      calibrationAlert?'warn':q?q.passed?'good':'bad':'')+
    check('shield','policy','Policy',policy,p?.halt || p?.violations_executed?'bad':p?.pending_approvals?'warn':'good')+
    check('cpu','swarm','Agent swarm',a?.in_flight ? a.in_flight+' active' : 'Idle',a?.in_flight?'info':'')+
    check('target','shots','Called Shots',shots?.misses ? shots.misses+' missed' : shots?.graded ? pct(shots.hit_rate)+' hits' :
      shots?.open ? shots.open+' open' : 'No calls',shots?.misses?'warn':shots?.graded?'good':'')+
    check('refresh','recovery','Recovery',k ? pretty(k.verdict || 'running') : 'No drills',k?tone(k.verdict):''));
}

function render() {
  renderStream();
  renderFinance();
  renderOperations();
  renderActivity();
  renderSystems();
  if ($('inspector').open) renderDetails();
}
$('tabs').onclick = event => {
  const tab=event.target.closest('[data-list]');
  if (!tab) return;
  list=tab.dataset.list;
  pages.ops=0;
  for (const b of $('tabs').children) b.setAttribute('aria-pressed',b===tab);
  renderStream();
  renderOperations();
};
$('views').onclick = event => {
  if (!event.target.dataset.view) return;
  for (const b of $('views').children) {
    b.setAttribute('aria-pressed',b===event.target);
    $(b.dataset.view).classList.toggle('selected',b===event.target);
  }
  render();
};
document.addEventListener('click',event=>{
  const page = event.target.closest('[data-page]');
  if (page) {
    pages[page.dataset.page] += Number(page.dataset.step);
    render();
  }
  const detail = event.target.closest('[data-detail]');
  if (detail) openDetail(detail.dataset.detail,detail.dataset.id);
});
$('fullscreen').hidden=!document.fullscreenEnabled;
$('fullscreen').onclick=async()=>{
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await document.documentElement.requestFullscreen();
  } catch { $('fullscreen').title='Full screen unavailable' }
};
document.addEventListener('fullscreenchange',()=>{
  const full = document.fullscreenElement;
  const title = full ? 'Exit full screen' : 'Enter full screen';
  $('fullscreen').setAttribute('aria-label',title);
  $('fullscreen').title=title;
  $('fullscreen').innerHTML=icon(full?'shrink':'expand');
});
new ResizeObserver(()=>render()).observe(document.body);

// Refresh each feed independently. A slow response cannot overwrite a newer one.
async function poll(name) {
  const f = feeds[name];
  if (f.busy) return;
  f.busy=true;
  try {
    const response = await f.get({cache:'no-store',signal:AbortSignal.timeout(5000)});
    if (!response.ok) throw new Error(response.status);
    data[name]=await response.json();
    f.received=Date.now();
    f.failed=false;
  } catch {
    f.failed=true;
  } finally {
    f.busy=false;
  }
  if (f.lastFailure !== f.failed) {
    localEvents.unshift({path:{status:'radio',economy:'trend',ops:'layers'}[name],topic:'stream',
      title:(name==='ops'?'Operations':pretty(name))+' feed '+(f.failed?'unavailable':'connected'),
      sub:utc(Date.now())+' UTC',color:f.failed?'bad':'good'});
    localEvents.length=Math.min(localEvents.length,12);
    f.lastFailure=f.failed;
  }
  render();
}
const refresh = () => Object.keys(feeds).forEach(poll);
function clock() {label('clock',utc(Date.now()))}
$('refresh').onclick = () => {
  refresh();
  $('refresh').classList.add('busy');
  setTimeout(()=>$('refresh').classList.remove('busy'),700);
};
document.addEventListener('visibilitychange',()=>{if (!document.hidden) refresh()});
clock();
setInterval(clock,1000);
for (const [name,feed] of Object.entries(feeds)) {
  poll(name);
  setInterval(()=>poll(name),feed.interval);
}
initDetails();
