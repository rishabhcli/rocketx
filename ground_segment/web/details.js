// Detail categories share one keyboard-accessible dialog. Keep selection by ID
// across refreshes so an incoming event cannot silently replace a record.
const categories = {
  status: {stream:'Stream health',missions:'Missions',poll:'GO / NO-GO',qualification:'Qualification',
    policy:'Policy',swarm:'Agent swarm',shots:'Called Shots',recovery:'Recovery',narrator:'Narrator'},
  economy: {fleet:'Fleet overview',value:'Net economic value',cash:'Cash position',revenue:'Revenue',
    spend:'Spending',desk:'Market desk',opportunities:'Compute opportunities',scenarios:'First-flight scenarios',
    starter:'Starter cash',coverage:'Coverage',priorities:'Priorities'},
  ops: {stands:'Test stands',approvals:'Approvals',trace:'Decision trace',programs:'Qualification missions'}
};
let topic = 'stream', selectedId = '';
const sourceFor = key => Object.keys(categories).find(name=>key in categories[name]);
const ticks = value => value == null ? '—' : num(value)+' ticks';
const lane = key => ({b_compute:'Orbital compute',c_energy:'Beamed power'}[key] || pretty(key));
const tickLabel = v => v == null ? '—' : 'Tick '+num(v);
const record = (id,title,rows) => ({id:String(id),title,rows});
const note = (label,value) => [label,value,'note'];
const summary = rows => [record('','Overview',rows)];

function statusDetails(key,s) {
  const p = s.policy, g = s.go_poll, gl = g.latest, k = s.chaos.last, w = s.swarm;
  const cal = s.calibration, cs = s.called_shots, cn = s.canaries;
  switch (key) {
    case 'missions': return s.missions.map(m=>record(m.mission_id,m.mission_id,[
      ['Mission',m.mission_id],['Workflow',pretty(m.workflow)],['State',pretty(m.state)],
      ['Since',tickLabel(m.state_since_tick)],['Latest evidence',m.last_evidence_ref]
    ]));
    case 'qualification': {
      const overview = [['Calibration',cal.calibration_id],['Verdict',cal.verdict],
        ...cal.violations.map(v=>note('Violation',v))];
      return s.qualification.length ? s.qualification.map(q=>record(q.qual_id,q.qual_id+' · '+q.gate,[
        ['Qualification',q.qual_id],['Gate',q.gate],['Result',q.passed?'Pass':'Fail'],
        note('Program',q.program_hash),...overview
      ])) : summary([['Qualification','No completed runs'],...overview]);
    }
    case 'policy': return summary([
      ['Dispatch',p.halt?'Halted':'Not halted'],['Violations executed',p.violations_executed],
      ['Violations attempted',p.violations_attempted],['Pending approvals',p.pending_approvals],
      ['Tier 2',s.tier.tier2_unlocked?'Unlocked':'Locked']
    ]);
    case 'poll': return summary([
      ...(gl ? [['Latest poll',gl.poll_id],['Mission',gl.mission_id],['Decision',gl.decision.toUpperCase().replace('_','-')],
        ['As of',tickLabel(gl.tick)],...gl.votes.map(v=>[pretty(v.station),pretty(v.vote)+(v.ref?' · '+v.ref:'')]),
        ['Predictions',gl.prediction_ids.join(', ') || '—']] : [['Latest poll','No polls yet']]),
      ['Polls',g.polls],['GO / NO-GO / hold',[g.go,g.no_go,g.hold].join(' / ')],
      ['Launches after GO',g.launches_after_go],['Failures after GO',g.failures_after_go]
    ]);
    case 'swarm': return summary([
      ['Tasks in flight / peak',w.in_flight+' / '+w.peak_concurrency],['Canary types caught',cn.types_caught+' / '+cn.types_total],
      ['Reviewer approval',pct(w.reviewer_approval_rate)],['Last hour · real USD',usd(w.usd_last_hour,4)],
      ['Total incl. canaries · real USD',usd(w.usd_total,4)],['Median latency',num(w.p50_latency_s,2)+' s'],
      ...Object.entries(w.tasks_by_role).map(([role,r])=>[pretty(role),
        r.done+' done · '+r.failed+' failed · '+r.refused+' refused · '+r.expired+' expired']),
      ...cn.runs.map(r=>[r.canary_id+' · '+r.run_mode,r.caught?'Caught · '+r.caught_layer:'Missed'])
    ]);
    case 'shots': {
      const results = [['Hit rate',pct(cs.hit_rate)],['Registered / graded',cs.registered+' / '+cs.graded],
        ['Hits / misses',cs.hits+' / '+cs.misses],['Void / open',cs.void+' / '+cs.open]];
      return cs.latest.length ? cs.latest.map(x=>record(x.prediction_id,x.prediction_id+' · '+pretty(x.status),[
        ['Prediction',x.prediction_id],['Result',pretty(x.status)],['Metric',pretty(x.kind)+' · '+x.metric],
        ['Expected range',x.lo+' – '+x.hi],['Observed',x.observed],['Made',tickLabel(x.made_tick)],
        ['Basis',x.basis_ref],['Evidence',x.observed_ref],...results
      ])) : summary(results);
    }
    case 'recovery': return summary(k ? [
      ['Drill',k.drill_id],['Target',k.target],['Verdict',k.verdict || 'Running'],
      ['Recovery time',k.downtime_ms==null?'—':num(k.downtime_ms/1000,2)+' s'],
      ['Fencing token',(k.fencing_before??'—')+' → '+(k.fencing_after??'—')],
      ['Duplicate actions',k.duplicate_actions],['Missions resumed',k.missions_resumed],
      ['Batches resent',k.batches_resent],['Stream gaps opened',k.stream_gaps_opened],
      ['Backfilled packets',k.backfilled_packets],['Unrecovered gaps',k.unrecovered_gaps],['Drills run',s.chaos.drills]
    ] : [['Drills run',s.chaos.drills]]);
    case 'narrator': return s.narrator.map(n=>record(n.tick+' '+n.caption,tickLabel(n.tick)+' · '+n.caption,[
      ['As of',tickLabel(n.tick)],['Severity',pretty(n.severity)],note('Caption',n.caption)
    ]));
  }
}
function opsDetails(key,o) {
  switch (key) {
    case 'stands': return o.stands.map(r=>record(r.stand_run_id,r.stand_run_id,[
      ['Test stand',r.stand_run_id],['Scenario',r.scenario || r.label || r.kind],['Mission',r.mission_id],
      ['Created',tickLabel(r.created_tick)],['Result',r.passed==null?pretty(r.status):r.passed?'Pass':'Fail'],
      ['Outcome',r.outcome],['Minimum health',pct(r.min_health)],['Run cost',usd(r.cost_usd,2)],
      ['Stand spend to date',usd(o.stand_spend_usd,2)],
      ...(r.fields_recognised===false?[note('Unknown fields',r.response_keys.join(', '))]:[])
    ]));
    case 'approvals': return o.approvals.map(a=>record(a.approval_id,a.approval_id,[
      ['Request',a.approval_id],['Due',tickLabel(a.deadline_tick)],['Rule',a.rule_id],['Intent',a.intent_ref],
      note('Summary',a.summary),note('Admin command',a.command)
    ]));
    case 'programs': return o.qualify.map(m=>record(m.mission_id,m.mission_id,[
      ['Mission',m.mission_id],['State',pretty(m.state)],['Since',tickLabel(m.since_tick)],
      ['Evidence',m.evidence_ref],note('Program',m.program)
    ]));
    case 'trace': return o.trace.map(b=>record(b.batch_id,b.batch_id,[
      ['Directive',b.directive_id || 'Human or reflex'],['Mission',b.mission_id],['Batch',b.batch_id],
      ['Sent',tickLabel(b.sent_tick)],['Step',pretty(b.step)],['Status',pretty(b.status)],
      ['Receipts OK',b.receipts_ok+' / '+b.receipts_total],['Receipt',b.receipt_ref],note('Actions',b.actions.join(', ')),
      ...(b.forecast ? Object.entries(b.forecast).map(([k,v])=>['Forecast · '+pretty(k),typeof v==='object'?JSON.stringify(v):v])
        : [['Forecast','No forecast']])
    ]));
  }
}
function economyDetails(key,e) {
  const m = e.money, r = e.revenue, b = e.spend, d = e.desk, w = e.market_watch, pad = e.second_dish;
  const opts = e.compute_opportunities || [];
  const starter = opts.find(o=>o.starter_scenario)?.starter_scenario;
  if (e.tick == null && ['cash','revenue','value'].includes(key))
    return summary([['Telemetry','Waiting for the first sample'],['Reserve floor',usd(m.reserve_floor_usd)]]);
  switch (key) {
    case 'fleet': return e.resources.fleet.map(a=>record(a.assembly_id,a.label || a.assembly_id,[
      ['Asset',a.label || a.assembly_id],['ID',a.assembly_id],['Telemetry',tickLabel(a.as_of_tick)+(behind(a.as_of_tick)?' · Stale':'')],
      ['State',a.alive?pretty(a.status || 'online'):'Offline'],['Fault',a.fault?'Yes':'No'],
      ['Node',a.node_id],['Link',pretty(a.link_tier)],['Health',pct(a.health)],['Fuel (t)',num(a.fuel_t,3)],
      ['Battery (kWh)',num(a.battery_kwh,2)],['Bus temperature (K)',num(a.bus_temp_k,1)]
    ]));
    case 'value': return summary([
      ['Net economic value',usd(m.nev_usd,2)],['Source',m.nev_source],
      ['NEV sample',tickLabel(m.nev_as_of_tick)+(m.nev_stale?' · Stale':'')],
      ['Starting NEV',usd(m.nev_start_usd,2)],['Change',usd(m.nev_change_usd,2)],
      ['Change since start',m.nev_change_pct==null?'—':num(m.nev_change_pct,2)+'%'],['Cash balance',usd(m.cash_usd,2)],
      ...e.nev_experiments.map(x=>[x.experiment_id,x.verdict || 'Pending'])
    ]);
    case 'cash': return summary([
      ['Free cash',usd(m.free_cash_usd,2)],['Cash balance',usd(m.cash_usd,2)],['Debt',usd(m.debt_usd,2)],
      ['Reserve floor',usd(m.reserve_floor_usd)],['Committed to missions',usd(m.committed_missions_usd,2)],
      ['RFP delivery reserve',usd(m.rfp_delivery_reserved_usd,2)],
      ['Net burn / tick',usd(m.net_burn_per_tick_usd,2)],['Runway to reserve',ticks(m.runway_ticks_to_reserve)],
      ['Order escrow',usd(m.escrow_orders_usd,2)],['RFP bond escrow',usd(m.escrow_rfp_bonds_usd,2)],
      ['Unreconciled cash movement',usd(b.unreconciled_usd,2)],['Receipts awaiting cost',b.unpriced_count]
    ]);
    case 'revenue': return summary([
      ['Cumulative revenue',usd(r.cum_usd,2)],...Object.entries(r.per_tick_by_lane).flatMap(([k,v])=>[
        [lane(k)+' / tick',usd(v,2)],[lane(k)+' · 30-tick average',usd(r.avg_30_ticks_by_lane[k],2)]
      ]),['LLM last hour · real USD',usd(e.real_usd.llm_last_hour_usd,2)],
      ['LLM total excl. canaries · real USD',usd(e.real_usd.llm_total_usd,2)]
    ]);
    case 'spend': return summary([
      ['Since',tickLabel(b.from_tick)],['Simulated spend',usd(b.cash_spent_total_usd,2)],
      ['Test stands',usd(b.hitl_usd,2)],['State pull overage',usd(b.state_pull_overage_usd,2)],
      ['Peer trading fees',usd(b.p2p_fees_usd,2)],['Receipt costs',usd(b.receipt_cost_usd,2)],
      ['Unreconciled',usd(b.unreconciled_usd,2)],['Receipts awaiting cost',b.unpriced_count],
      ...b.unpriced_receipts.map(ref=>['Unpriced',ref])
    ]);
    case 'desk': return summary([
      ['Desk exposure',usd(d.exposure_usd,2)],['Desk P&L',d.pnl_usd==null?'P&L unavailable':usd(d.pnl_usd,2)+' · measured'],
      ['Open orders / fills',d.open_orders+' / '+d.fills],['Resting bids',w.bids],['Resting asks',w.asks],
      ['Recent trades',w.recent_trades],['Open bid windows',w.bid_windows_open],['RFPs seen',w.rfps_seen],
      ['License asks at or above floor',(w.license_asks_at_floor??'—')+' / '+(w.license_asks??'—')],
      ['Executable candidates',opts.filter(o=>o.eligible===true).length],['On hold',opts.filter(o=>o.eligible!==true).length]
    ]);
    case 'opportunities': return [...opts].sort((a,b)=>Number(b.eligible)-Number(a.eligible)).map(o=>
      record([o.destination_node,o.kit_blueprint_id,o.spaceport_id].join('/'),o.destination_node+' · '+o.kit_blueprint_id,[
        ['Eligibility',o.eligible===true?'Executable':'On hold'],['Destination',o.destination_node],
        ['Kit',o.kit_blueprint_id],['As of',tickLabel(o.as_of_tick)],['Cost',usd(o.cost_usd,2)],
        ['Cost basis',o.launch_cost_source],['Expected revenue / tick',usd(o.expected_revenue_per_tick_usd,2)],
        ['Payback',ticks(o.payback_ticks)],...(o.downside_net_usd==null?[]:[
          ['Downside cash after '+ticks(o.downside_ticks),usd(o.downside_net_usd,2)],
          note('Downside assumptions','80% uptime, worst recent market and 10% cost buffer.')]),
        ...(o.hold_reasons || []).map(reason=>note('Hold reason',reason))
      ]));
    case 'scenarios': return e.payback.filter(p=>p.option_key.startsWith('cluster_sso_') || p.lane==='c_energy').map(p=>{
      const a=p.scenario || {};
      return record(p.option_key,p.option_key,[
        ['Option',p.option_key],['Assumption',p.lane==='c_energy'?'Power · 2 MWh/tick':'SSO · 88% duty'],
        ['Capital cost',usd(p.capex_usd)],['Revenue / tick',usd(p.revenue_per_tick_usd,2)],
        ['Payback',p.payback_ticks==null?'Cost incomplete':ticks(Math.ceil(p.payback_ticks))],
        ['Recovery at 80% uptime',a.payback_at_80pct_uptime==null?'—':ticks(Math.ceil(a.payback_at_80pct_uptime))],
        ['Cash after 200 ticks',usd(a.net_cash_at_200_ticks)],['Power to match SSO (MWh/tick)',num(a.match_sso_gross_mwh,2)],
        note('Assumptions','Existing starter. Excludes replacement, failures, repairs and operating fees. Power delivery is unverified.')
      ]);
    });
    case 'starter': return starter ? summary([
      ['Time horizon',ticks(starter.ticks)],['Home dish · 80% uptime',usd(starter.home_net_usd)],
      ['Home · worst market + 10% cost buffer',usd(starter.home_downside_net_usd)],
      ['Assumed fee per missed pass',usd(starter.assumed_external_pass_fee_usd)],
      ['Full coverage',usd(starter.full_peering_net_usd)],['Full coverage · worst market + buffer',usd(starter.full_peering_downside_net_usd)],
      note('Assumptions','External coverage is hypothetical. Uses the upper fuel estimate. No lease is authorized.')
    ]) : [];
    case 'coverage': return summary([
      ['30-tick compute / tick',usd(pad.observed_usd_per_tick,2)],['Measured coverage',pct(pad.coverage)],
      ['Incremental revenue / tick',usd(pad.incremental_usd_per_tick,2)],['Payback',ticks(pad.payback_ticks)],
      ...(pad.hold_reasons || []).map(r=>note('Hold reason',r)),note('Assessment',e.priorities[1]?.why)
    ]);
    case 'priorities': return e.priorities.map(p=>record(p.rank,p.rank+' · '+p.action,[
      note('Action',p.action),note('Reason',p.why),['Basis',p.basis],['Evidence',p.refs.join(', ') || '—']
    ]));
  }
}

function detailRecords(name) {
  const s = data.status;
  if (topic==='stream') return summary([
    ...Object.entries(feeds).map(([key,f])=>[pretty(key)+' feed',
      (stale(key)?'Offline':f.received?'Connected':'Connecting')+(f.received?' · '+utc(f.received)+' UTC':'')]),
    ['Stream tick',hasPackets()?num(s.last_tick):'No packets'],
    ['Epoch / sequence',hasPackets()?s.stream_epoch+' / '+s.last_seq:'—'],
    ['Packet age at sync',hasPackets()?num(s.last_packet_age_s,1)+' s':'—'],
    ['Lease holder',s?.lease.holder || 'None'],['Fencing token',s?.lease.fencing_token],
    ['Lease remaining at sync',s?.lease.holder?num(s.lease.expires_in_s,1)+' s':'—'],
    ['Economy sample',tickLabel(data.economy?.tick)]
  ]);
  if (!data[name]) return [];
  return {status:statusDetails,ops:opsDetails,economy:economyDetails}[name](topic,data[name]);
}

function openDetail(key,id='') {
  topic=key;
  selectedId=id;
  pages.detail=0;
  if (!$('inspector').open) $('inspector').showModal();
  renderDetails();
}

// Measure actual line wrapping and paginate the facts, splitting very long notes
// (including evidence IDs) only when a single fact cannot fit a whole page.
function showFacts(rows) {
  const container=$('detail-rows');
  const limit=container.clientHeight;
  if (!limit) return;
  const signature=JSON.stringify([limit,container.clientWidth,rows]);
  if (container.signature!==signature) {
    const groups=[[]];
    let used=0;
    const pending=rows.slice();
    const measure=document.createElement('div');
    container.append(measure);
    while (pending.length) {
      const [key,value,kind='']=pending.shift();
      const row=document.createElement('div');
      row.className='fact '+kind;
      const name=document.createElement('span'), val=document.createElement('b');
      name.textContent=key;
      val.textContent=value??'—';
      row.append(name,val);
      measure.replaceChildren(row);
      const text=val.textContent;
      if (row.offsetHeight>limit && text.length>1) {
        const cut=Math.ceil(text.length/2);
        pending.unshift([key,text.slice(0,cut),kind],[key+' …',text.slice(cut),kind]);
        continue;
      }
      const h=row.getBoundingClientRect().height;
      if (used+h>limit && used>0) {groups.push([]); used=0}
      used+=h;
      groups.at(-1).push(row);
    }
    measure.remove();
    container.signature=signature;
    container.groups=groups;
    container.page=null;
  }
  renderPager('detail',container.groups.length);
  if (container.page!==pages.detail) {
    container.replaceChildren(...container.groups[pages.detail]);
    container.page=pages.detail;
  }
}

function renderDetails() {
  const name=sourceFor(topic);
  label('title',categories[name][topic]);
  const records=detailRecords(name);
  const items=$('item');
  const selected=selectedId ? records.find(r=>r.id===selectedId) : records[0];
  if (!selectedId && selected) selectedId=selected.id;
  $('record-select').hidden = records.length<=1 && (!records.length || !!selected);
  html('item',(!selected?'<option disabled value="">Choose record</option>':'')+
    records.map(r=>`<option value="${esc(r.id)}">${esc(r.title)}</option>`).join(''));
  items.value=selected?.id || '';
  $('previous-record').disabled = items.selectedIndex <= (selected ? 0 : 1);
  $('next-record').disabled = items.selectedIndex >= items.length - 1;
  $('topic').value=topic;
  const f=feeds[name], old=stale(name);
  label('source','/'+name+(old?' · Offline':f.received?' · '+utc(f.received)+' UTC':' · Connecting')+
    (name==='economy' && data.economy?.tick!=null?' · '+tickLabel(data.economy.tick):''),
    old?'bad':name==='economy' && behind(data.economy?.tick)?'warn':'');
  showFacts(selected?.rows || [['Status',selectedId?'Record no longer in feed':old?'Feed unavailable':'No records yet']]);
}

function initDetails() {
  html('topic',Object.entries(categories).map(([source,group])=>
    `<optgroup label="${pretty(source)}">`+Object.entries(group).map(([key,title])=>
      `<option value="${key}">${title}</option>`).join('')+'</optgroup>').join(''));
  $('topic').onchange=()=>openDetail($('topic').value);
  $('item').onchange=()=>openDetail(topic,$('item').value);
  $('previous-record').onclick=()=>openDetail(topic,$('item').options[$('item').selectedIndex-1].value);
  $('next-record').onclick=()=>openDetail(topic,$('item').options[$('item').selectedIndex+1].value);
  $('close').onclick=()=>$('inspector').close();
  $('inspector').onclick=event=>{
    if (event.target!==$('inspector')) return;
    const bounds=$('inspector').getBoundingClientRect();
    if (event.clientX<bounds.left || event.clientX>bounds.right || event.clientY<bounds.top || event.clientY>bounds.bottom)
      $('inspector').close();
  };
}
