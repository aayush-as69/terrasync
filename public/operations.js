'use strict';

const element = id => document.getElementById(id);
const state = {actor:null, wards:[], departments:[], officers:[], issues:[], selected:null, map:null, layers:null, detailRequest:0};
const statusLabels = {Reported:'Reported',Acknowledged:'Acknowledged',InProgress:'In progress',Blocked:'Blocked',Reopened:'Reopened',Resolved:'Resolved',Verified:'Verified'};
const actions = {Acknowledged:'Acknowledge',InProgress:'Start or resume work',Blocked:'Mark blocked',Resolved:'Mark resolved'};
const sla = {unknown:'No deadline',overdue:'Overdue',duesoon:'Due soon',ontrack:'On track',met:'Met',breached:'Breached'};
const eventLabels = {reported:'Report received',assigned:'Worker assigned',unassigned:'Worker removed',routing:'Routing updated',note:'Progress note',evidence:'Repair photo added',reopened:'Reopened by citizen',verified:'Verified by citizen',escalated:'Escalated',reassignment_requested:'Reassignment requested'};
const filters = ['ward','department','status','sla','query'];

function node(tag, content, className){
  const result = document.createElement(tag);
  if(content != null) result.textContent = content;
  if(className) result.className = className;
  return result;
}

function button(label, handler, className){
  const result = node('button', label, className);
  result.type = 'button';
  result.addEventListener('click', handler);
  return result;
}

function options(select, pairs, first){
  const previous = select.value;
  select.replaceChildren(...(first ? [new Option(first,'')] : []), ...pairs.map(([value,label])=>new Option(label,value)));
  if([...select.options].some(option=>option.value===previous)) select.value = previous;
}

async function request(url, options){
  const response = await fetch(url, options);
  const payload = await response.json().catch(()=>({}));
  if(!response.ok){
    const error = new Error(payload.error || (response.status===404 ? 'This report is unavailable.' : 'Could not complete the request.'));
    error.status = response.status;
    throw error;
  }
  return payload;
}

const json = (method, payload) => ({method,headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
const issueApi = issue => '/api/staff/issues/' + issue.id;
const citizenApi = issue => '/api/issues/' + issue.id;
const announce = value => { element('page-message').textContent = value; };
const dateText = value => value ? new Date(value).toLocaleString() : 'None';
const roleCanAssign = () => state.actor.role !== 'field_officer';

function ensureMap(){
  if(state.map || state.actor.role==='field_officer' || typeof L==='undefined') return;
  state.map = L.map('incident-map', {scrollWheelZoom:false}).setView([28.55,77.4],11);
  state.layers = L.layerGroup().addTo(state.map);
  state.map.on('zoomend',renderQueue);
  request('/api/staff/ward-boundaries').then(collection=>{
    if(collection.features.length) L.geoJSON(collection,{interactive:false,style:{weight:1,color:'#83e2c2',fillOpacity:0.06}}).addTo(state.map);
    state.layers.bringToFront?.();
  }).catch(()=>{});
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom:19, attribution:'&copy; OpenStreetMap contributors'
  }).on('tileerror',()=>{
    element('map-note').textContent = 'Basemap unavailable. Pins and the queue still use report data.';
  }).addTo(state.map);
}

function visibleIssues(){
  const chosen = Object.fromEntries(filters.map(key=>[key,element('filter-'+key).value]));
  const query = chosen.query.toLowerCase().trim();
  return state.issues.filter(issue=>
    (!chosen.ward || (issue.ward || 'Unconfirmed')===chosen.ward) &&
    (!chosen.department || String(issue.department_id)===chosen.department) &&
    (!chosen.status || issue.status===chosen.status) &&
    (!chosen.sla || issue.sla_state===chosen.sla) &&
    (!query || [issue.issue_code,issue.title,issue.location_text].some(value=>value?.toLowerCase().includes(query)))
  );
}

function exportQueue(){
  const cell = value => {
    const text = String(value ?? '');
    const safe = /^[\t\r\n]|^\s*[=+@-]/.test(text) ? "'" + text : text;
    return '"' + safe.replaceAll('"','""') + '"';
  };
  const rows = [['Tracking code','Incident ward','Department','Status','SLA state','Deadline (UTC)']];
  for(const issue of visibleIssues()) rows.push([
    issue.issue_code, issue.ward, issue.department, statusLabels[issue.status] || issue.status,
    sla[issue.sla_state], issue.sla_due_at
  ]);
  const data = rows.map(row=>row.map(cell).join(',')).join('\r\n');
  const url = URL.createObjectURL(new Blob([data],{type:'text/csv;charset=utf-8'}));
  const link = node('a');
  link.href=url;
  link.download='terrasync-issue-queue.csv';
  link.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}

function renderQueue(){
  const issues = visibleIssues();
  element('export-queue').disabled = !issues.length;
  element('queue-count').textContent = issues.length + (issues.length===1 ? ' report' : ' reports');
  const queue = element('queue');
  queue.replaceChildren();
  for(const issue of issues){
    const row = node('tr');
    row.dataset.selected = String(issue.id===state.selected);
    const label = button(issue.title,()=>selectIssue(issue.id,true),'case-link');
    label.setAttribute('aria-pressed',row.dataset.selected);
    label.append(node('span',issue.issue_code,'issue-ref'));
    const first = node('td');
    first.append(label);
    const deadline = node('td');
    deadline.append(node('span',sla[issue.sla_state] || 'No deadline','pill '+issue.sla_state));
    row.append(first,node('td',issue.ward || 'Unconfirmed'),node('td',statusLabels[issue.status] || issue.status),deadline);
    queue.append(row);
  }
  if(!issues.length){
    const cell = node('td','No matching reports.');
    cell.colSpan=4;
    const row=node('tr');
    row.append(cell);
    queue.append(row);
  }
  if(state.layers){
    const mapped = issues.filter(issue=>issue.lat!=null && issue.lng!=null);
    element('map-count').textContent = mapped.length + ' mapped';
    state.layers.clearLayers();
    const concentration = element('toggle-density').getAttribute('aria-pressed')==='true';
    const snap = concentration ? 54 : 28;
    const groups = new Map();
    for(const issue of mapped){
      const latlng = [Number(issue.lat),Number(issue.lng)];
      const point = state.map.project(latlng);
      const cell = issue.id===state.selected && !concentration ? 'selected' : Math.floor(point.x/snap)+':'+Math.floor(point.y/snap);
      if(!groups.has(cell)) groups.set(cell,[]);
      groups.get(cell).push({issue,latlng});
    }
    for(const group of groups.values()){
      const [first] = group;
      const location = first.latlng.map((_,index)=>group.reduce((total,row)=>total+row.latlng[index],0)/group.length);
      if(concentration || group.length>1){
        const marker=L.circleMarker(location,{radius:Math.min(25,8+2*group.length),fillOpacity:.5,
          fillColor:'#5ac6b4',color:'#9bf7de',weight:1});
        marker.bindTooltip(node('span',group.length+(group.length===1?' report':' reports')))
          .on('click',()=>state.map.setView(location,Math.min(18,state.map.getZoom()+2))).addTo(state.layers);
        continue;
      }
      const {issue} = first;
      const active = issue.id===state.selected;
      const colour = issue.sla_state==='overdue' ? '#dd655f' : issue.ai_needs_review ? '#daa765' : '#6fcea9';
      const marker = L.circleMarker(location,{radius:active?9:6,fillOpacity:.9,fillColor:colour,color:active?'#fff':colour,weight:active?3:1});
      marker.bindTooltip(node('span',issue.issue_code + ' · ' + issue.title));
      marker.on('click',()=>selectIssue(issue.id,false)).addTo(state.layers);
    }
  }
}

function field(label, control){
  control.setAttribute('aria-label', label);
  const outer = node('label',label);
  outer.append(control);
  return outer;
}

function photoLink(url, label){
  const link = node('a');
  link.href = url;
  const picture = node('img');
  picture.src = url;
  picture.alt = label;
  link.append(picture);
  return link;
}

function renderTriage(issue, detail){
  if(!issue.triage) return;
  const {submitted,recommendation,display} = issue.triage;
  const info = node('dl');
  const categoryName = value => ({light:'Streetlights',waste:'Waste',road:'Roads',water:'Water',drain:'Drainage',dump:'Illegal dumping',green:'Parks',air:'Air and noise'})[value] || value;
  for(const [label,value] of [
    ['Submitted', [categoryName(submitted.category), submitted.severity].filter(Boolean).join(' · ') || 'Unspecified'],
    ['Gemini', recommendation.status==='done' ? [categoryName(recommendation.category),recommendation.severity,recommendation.department].filter(Boolean).join(' · ') : recommendation.status],
    ['Accepted',[categoryName(display.category),display.severity,display.department].filter(Boolean).join(' · ')],
    ['Policy',display.reason + (display.model?.startsWith('demo-') ? ' · simulated' : '')]
  ]) info.append(node('dt',label),node('dd',value));
  detail.append(node('h4','Triage decision'),info);
}

function renderActions(issue, detail, draft){
  if(['Resolved','Verified'].includes(issue.status)) return;
  const group = node('fieldset',null,'actions');
  const reason = node('textarea');
  reason.maxLength = 500;
  reason.rows = 2;
  reason.placeholder = 'Progress, blocker, or dispatch reason';
  reason.value = draft?.reason || '';
  group.append(field('Work note',reason));
  const localKey = 'terrasync-work-note-'+state.actor.staff_id+'-'+issue.id;
  const remember = node('input');
  remember.type='checkbox';
  try{
    const stored = sessionStorage.getItem(localKey);
    if(stored!==null){remember.checked=true;reason.value=draft?.reason ?? stored;}
  }catch(error){}
  const saveNote = ()=>{
    try{
      if(remember.checked) sessionStorage.setItem(localKey,reason.value);
      else sessionStorage.removeItem(localKey);
    }catch(error){}
  };
  remember.addEventListener('change',saveNote);
  reason.addEventListener('input',saveNote);
  group.append(field('Keep this note in this browser tab',remember));
  const statusMessage = node('p',null,'feedback');
  statusMessage.setAttribute('role','status');
  const controls = node('div',null,'action-buttons');
  const change = (label, payload, style) => button(label,e=>apply(e.currentTarget,issue,
    ()=>request(issueApi(issue),json('PATCH',{revision:issue.revision,reason:reason.value,...payload()})),statusMessage,()=>({reason:reason.value})),style);

  if(roleCanAssign() && !issue.escalation_level){
    controls.append(button('Escalate', event=>apply(event.currentTarget, issue,
      ()=>request(issueApi(issue)+'/escalate', json('POST',{revision:issue.revision,reason:reason.value})),
      statusMessage,()=>({reason:reason.value}))));
  }
  if(roleCanAssign()){
    const assignee = node('select');
    options(assignee,state.officers.filter(person=>person.dept===issue.department && (!person.ward || person.ward===issue.ward))
      .map(person=>[person.id,person.name]),'Unassigned');
    assignee.value = issue.assigned_staff_id || '';
    group.append(field('Field worker',assignee));
    controls.append(change('Save assignment',()=>({assigned_staff_id:Number(assignee.value)||null})));
  }
  if(state.actor.role==='super_admin'){
    const ward = node('select');
    const department = node('select');
    options(ward,state.wards.map(value=>[value.ward_id,value.ward_name]),'Choose incident ward');
    options(department,state.departments.map(value=>[value.dept_id,value.dept_name]),'Choose department');
    ward.value = state.wards.find(value=>value.ward_name===issue.ward)?.ward_id || '';
    department.value = issue.department_id || '';
    group.append(field('Incident ward',ward),field('Department owner',department));
    controls.append(change('Update routing',()=>({ward_id:Number(ward.value),department_id:Number(department.value)})));
  }

  if(['InProgress','Blocked'].includes(issue.status)){
    const photo = node('input');
    photo.type='file';
    photo.accept='image/jpeg,image/png,image/webp';
    group.append(field('Repair photo (up to 4 MB)',photo));
    controls.append(button('Upload repair photo',e=>{
      const file = photo.files[0];
      if(!file || file.size>4*1024*1024){statusMessage.textContent='Select a photo up to 4 MB.';return;}
      const form=new FormData();
      form.set('photo',file);
      form.set('revision',issue.revision);
      apply(e.currentTarget,issue,()=>request(issueApi(issue)+'/evidence',{method:'POST',body:form}),statusMessage,()=>({reason:reason.value}));
    }));
  }
  for(const status of issue.allowed_statuses || []) controls.append(change(actions[status],()=>({status}),status==='Blocked'?'':'primary'));
  controls.append(change('Save note',()=>({})));
  if(!roleCanAssign()) controls.append(change('Request reassignment',()=>({request_reassignment:true})));
  group.append(controls,statusMessage);
  detail.append(group);
}

async function apply(trigger, issue, run, statusMessage, readDraft){
  const group = trigger.closest('fieldset');
  group.disabled = true;
  statusMessage.textContent = '';
  const draft = readDraft();
  try{
    await run();
    try{sessionStorage.removeItem('terrasync-work-note-'+state.actor.staff_id+'-'+issue.id);}catch(error){}
    await reload();
    announce(issue.issue_code + ' updated.');
    element('detail-heading')?.focus();
  }catch(error){
    if(error.status===409){
      await reload(draft).catch(()=>{});
      announce(error.message);
      element('detail-heading')?.focus();
    }else{
      statusMessage.textContent=error.status ? error.message : 'Connection lost. Your changes are still here.';
    }
  }finally{group.disabled=false;}
}

async function renderDetail(issue, draft){
  const detail = element('detail');
  const requestID = ++state.detailRequest;
  detail.replaceChildren();
  if(!issue){detail.append(node('p','Select a report from the queue.','muted'));return;}
  const title = node('h3',issue.title);
  title.id='detail-heading';
  title.tabIndex=-1;
  detail.append(title,node('p',issue.issue_code + ' · ' + (statusLabels[issue.status] || issue.status),'muted'),
    node('p',issue.desc_text || ''),node('p',(issue.ward || 'Unconfirmed ward') + (issue.location_text ? ' · ' + issue.location_text : ''),'muted'));
  const facts = node('dl');
  for(const [label,value] of [['Department',issue.department || 'City review'],['Worker',issue.officer_name || 'Unassigned'],['Deadline',dateText(issue.sla_due_at)],['SLA',(sla[issue.sla_state] || 'No deadline') + (issue.escalation_level ? ' · Escalated' : '')]]){
    facts.append(node('dt',label),node('dd',value));
  }
  detail.append(facts);
  renderTriage(issue,detail);
  const evidence = node('div',null,'evidence-strip');
  if(issue.photo_url) evidence.append(photoLink(issue.photo_url,'Citizen report photo'));
  detail.append(evidence);
  renderActions(issue,detail,draft);
  detail.append(node('h4','Case timeline'));
  const timeline = node('ol',null,'timeline');
  timeline.append(node('li','Loading history…'));
  detail.append(timeline);
  try{
    const [history,photos]=await Promise.all(['history','evidence'].map(path=>request(citizenApi(issue)+'/'+path)));
    if(requestID!==state.detailRequest) return;
    timeline.replaceChildren();
    photos.forEach(photo=>evidence.append(photoLink(photo.url,'Field repair photo')));
    for(const event of history){
      const item=node('li');
      item.append(node('strong',eventLabels[event.action] || statusLabels[event.status] || event.status),
        document.createTextNode(' · '+dateText(event.changed_at)));
      if(event.reason) item.append(node('div',event.reason));
      timeline.append(item);
    }
    if(!history.length) timeline.append(node('li','No recorded events.'));
  }catch(error){
    timeline.replaceChildren(node('li','Could not load the timeline. Use Refresh to try again.'));
  }
}

function selectIssue(id, pan){
  state.selected=id;
  const issue=state.issues.find(row=>row.id===id);
  renderQueue();
  renderDetail(issue);
  if(pan && state.map && issue?.lat!=null && issue.lng!=null){
    state.map.setView([Number(issue.lat),Number(issue.lng)],14,{animate:false});
  }
  element('detail-heading')?.focus({preventScroll:window.innerWidth>880});
}

let loadedVersion;
async function reload(draft){
  const [configuration,officers,issues,kpis,version]=await Promise.all(
    ['config','officers','issues','dashboard-kpis','queue-version'].map(path=>request('/api/staff/'+path)));
  loadedVersion = JSON.stringify(version);
  element('queue-status').textContent='Queue connected';
  Object.assign(state,{wards:configuration.wards,departments:configuration.departments,categories:configuration.categories,officers,issues});
  const wardNames=[...new Set([...state.wards.map(ward=>ward.ward_name),'Unconfirmed'])];
  options(element('filter-ward'),wardNames.map(name=>[name,name]),'All wards');
  options(element('filter-department'),state.departments.map(dep=>[dep.dept_id,dep.dept_name]),'All departments');
  options(element('filter-status'),Object.entries(statusLabels),'All statuses');
  options(element('policy-ward'),state.wards.map(ward=>[ward.ward_id,ward.ward_name]));
  syncPolicyHours();
  const totals=kpis.totals;
  element('metric-total').textContent=totals.total_issues;
  element('metric-overdue').textContent=totals.overdue;
  element('metric-verified').textContent=totals.verified;
  element('metric-sla').textContent=totals.sla_performance_pct==null ? '–' : totals.sla_performance_pct+'%';
  ensureMap();
  const selected=issues.find(row=>row.id===state.selected);
  renderQueue();
  await renderDetail(selected,draft);
}

function syncPolicyHours(){
  element('policy-hours').value=state.wards.find(ward=>String(ward.ward_id)===element('policy-ward').value)?.sla_hours || '';
}

element('toggle-density').addEventListener('click',event=>{
  const button=event.currentTarget;
  button.setAttribute('aria-pressed',String(button.getAttribute('aria-pressed')!=='true'));
  renderQueue();
});
function setTheme(light){
  document.body.classList.toggle('light-theme',light);
  const toggle=element('toggle-theme');
  toggle.setAttribute('aria-pressed',String(light));
  toggle.textContent=light?'Dark theme':'Light theme';
}
try{setTheme(localStorage.getItem('terrasync-theme')==='light');}catch(error){}
element('toggle-theme').addEventListener('click',()=>{
  const next=!document.body.classList.contains('light-theme');
  setTheme(next);
  try{localStorage.setItem('terrasync-theme',next?'light':'dark');}catch(error){}
});
element('export-queue').addEventListener('click',exportQueue);
for(const filter of filters) element('filter-'+filter).addEventListener('input',renderQueue);
element('refresh').addEventListener('click',()=>{
  const reason=element('detail').querySelector('textarea')?.value;
  reload({reason}).then(()=>announce('Queue updated.')).catch(error=>announce(error.message));
});
element('show-policy').addEventListener('click',e=>{
  element('policy').hidden=!element('policy').hidden;
  e.currentTarget.setAttribute('aria-expanded',String(!element('policy').hidden));
});
element('policy-ward').addEventListener('change',syncPolicyHours);
element('policy-form').addEventListener('submit',async event=>{
  event.preventDefault();
  try{
    await request('/api/staff/wards/'+element('policy-ward').value+'/sla',json('PATCH',{hours:Number(element('policy-hours').value)}));
    await reload();
    announce('SLA policy saved.');
  }catch(error){announce(error.message);}
});
element('sign-out').addEventListener('click',async ()=>{
  try{await request('/api/staff/logout',{method:'POST'});location.href='/';}
  catch(error){announce(error.message);}
});
(async ()=>{
  try{
    state.actor=await request('/api/staff/me');
    element('actor').textContent=state.actor.full_name;
    if(state.actor.role!=='field_officer') element('management-open').hidden=false;
    if(state.actor.role==='platform_admin'){
      element('workspace-title').textContent='Platform administration';
      element('workspace-description').textContent='Monitor database readiness and job outcomes.';
      for(const item of document.querySelectorAll('.ops-metrics,.filters,.workspace,#refresh')) item.hidden=true;
      element('management-open').textContent='Platform health';
      return;
    }
    element('show-policy').hidden=state.actor.role!=='super_admin';
    if(state.actor.role==='field_officer'){
      document.body.classList.add('worker');
      element('workspace-title').textContent='Field assignments';
      element('workspace-description').textContent='Work assigned to you, repair photos, and case updates.';
    }
    await reload();
    setInterval(async ()=>{
      if(document.hidden) return;
      try{
        const version = await request('/api/staff/queue-version');
        element('queue-status').textContent=JSON.stringify(version)===loadedVersion
          ? 'Queue connected' : 'New activity available. Refresh when ready.';
      }catch(error){element('queue-status').textContent='Connection lost. Your workspace is still open.';}
    },45000);
  }catch(error){
    if(error.status===401) location.href='/terrasync-admin-login.html';
    else announce('Could not load the workspace. Use Refresh to try again.');
  }
})();
