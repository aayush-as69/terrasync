'use strict';

const managementDialog = element('management-dialog');
const managementOutput = element('management-output');
const managementMessage = element('management-message');
let managementTab = 'reports';

function managementTable(columns, rows){
  const wrapper = node('div',null,'queue');
  const table = node('table');
  const header = node('thead');
  const names = node('tr');
  for(const name of columns){
    const cell = node('th',name);
    cell.scope='col';
    names.append(cell);
  }
  header.append(names);
  table.append(header);
  const body = node('tbody');
  for(const row of rows){
    const line=node('tr');
    for(const value of row) line.append(node('td',value ?? '—'));
    body.append(line);
  }
  table.append(body);
  wrapper.append(table);
  return rows.length ? wrapper : node('p','No matching records.','muted');
}

function reportForm(){
  const form = node('form',null,'management-form');
  const from = node('input');
  from.type='date';
  from.required=true;
  const to = from.cloneNode();
  to.value=new Date().toISOString().slice(0,10);
  from.value=new Date(Date.now()-29*86400000).toISOString().slice(0,10);
  const grouping=node('select');
  options(grouping,[['ward','Ward'],['department','Department'],['category','Category'],['day','Day'],['worker','Field worker']]);
  const compare = node('input');
  compare.type='checkbox';
  const results=node('section');
  const query = (start,end) => request('/api/staff/insights?'+new URLSearchParams({start,end,group:grouping.value}));
  function load(){
    let previous = Promise.resolve(null);
    if(compare.checked){
      const day=86400000;
      const begin=Date.parse(from.value);
      const last=Date.parse(to.value);
      if(Number.isFinite(begin) && Number.isFinite(last) && last>=begin){
        const iso=value=>new Date(value).toISOString().slice(0,10);
        previous=query(iso(begin-(last-begin)-day),iso(begin-day));
      }
    }
    Promise.all([query(from.value,to.value),previous]).then(([{groups,hotspots,start,end},baseline])=>{
      const rates = (value, sample) => sample ? Math.round((value/sample)*100)+'%' : '—';
      results.replaceChildren(
        node('h3','Civic performance · '+start+' to '+end),
        managementTable(['Group','Reports','Open','Verified','Verification rate','Reopened','Escalated','SLA met','Avg hours'],
          groups.map(row=>[row.label,row.reports,row.active,row.verified,rates(row.verified,row.reports),row.reopened,row.escalated,rates(row.sla_met,row.sla_sample),row.avg_hours])),
        node('p','Reports are grouped by UTC creation date. SLA compliance includes closed cases with a known deadline and resolution.','muted'),
        node('h3','Preventive inspection candidates'),
        node('p','Cells are approximately 1 km across. Each category needs at least three reports from three separate reporters.','muted'),
        managementTable(['Category','Approximate grid','Reports'], hotspots.map(row=>[row.category,row.lat_cell+', '+row.lng_cell,row.reports])),
        button('Print / Save PDF',()=>window.print())
      );
      if(baseline){
        const labels=[...new Set([...groups,...baseline.groups].map(row=>row.label))];
        results.append(node('h3','Previous period · '+baseline.start+' to '+baseline.end),
          managementTable(['Group','Current reports','Previous reports','Change'],
            labels.map(label=>{
              const now=groups.filter(row=>row.label===label).reduce((sum,row)=>sum+row.reports,0);
              const then=baseline.groups.filter(row=>row.label===label).reduce((sum,row)=>sum+row.reports,0);
              return [label,now,then,(now>then?'+':'')+(now-then)];
            })));
      }
      managementMessage.textContent='';
    }).catch(error=>{managementMessage.textContent=error.message;});
  }
  const submit=node('button','Run report');
  submit.type='submit';
  form.append(field('From',from),field('To',to),field('Group by',grouping),field('Compare previous period',compare),submit);
  form.addEventListener('submit',event=>{event.preventDefault();load();});
  managementOutput.append(form,results);
  load();
}

async function loadAudit(before){
  const {entries,next_before} = await request('/api/staff/audit'+(before ? '?before='+before : ''));
  managementOutput.replaceChildren(managementTable(['UTC time','Report','Event','Actor','Reason'],
    entries.map(row=>[row.changed_at,row.issue_code,eventLabels[row.action] || row.action,row.actor_type,row.reason])));
  if(next_before) managementOutput.append(button('Older events',()=>loadAudit(next_before).catch(error=>{
    managementMessage.textContent=error.message;
  })));
  if(before) managementOutput.append(button('Latest events',()=>loadAudit().catch(error=>{
    managementMessage.textContent=error.message;
  })));
}

async function loadPolicies(){
  const policies=await request('/api/staff/sla-policies');
  const form=node('form',null,'management-form');
  const department=node('select');
  options(department,state.departments.map(value=>[value.dept_id,value.dept_name]),'All departments');
  const category=node('select');
  options(category,state.categories.map(value=>[value.category_id,value.category_name]),'All categories');
  const priority=node('select');
  options(priority,[['high','High'],['med','Medium'],['low','Low']],'All priorities');
  const numeric=(minimum, maximum, value)=>{
    const input=node('input');
    Object.assign(input,{type:'number',min:minimum,max:maximum,value,required:true});
    return input;
  };
  const hours=numeric(1,720,48);
  const warning=numeric(0,720,4);
  const escalation=numeric(0,168,0);
  const submit=node('button','Add policy');
  submit.type='submit';
  form.append(field('Department',department),field('Category',category),field('Priority',priority),field('Resolution hours',hours),
    field('Warning hours',warning),field('Hours past due to escalate',escalation),submit);
  form.addEventListener('submit',async event=>{
    event.preventDefault();
    submit.disabled=true;
    try{
      await request('/api/staff/sla-policies',json('POST',{category_id:category.value || null, department_id:Number(department.value) || null,
        severity:priority.value || null,resolution_hours:Number(hours.value),warning_hours:Number(warning.value),escalation_hours:Number(escalation.value)}));
      await loadPolicies();
      managementMessage.textContent='Policy saved for future deadlines.';
    }catch(error){managementMessage.textContent=error.message;}
    finally{submit.disabled=false;}
  });
  managementOutput.replaceChildren(node('p','The most specific matching policy applies. Newer policies resolve ties.','muted'),form,
    managementTable(['Department','Category','Priority','Target hours','Warning hours','Escalation hours'],
      policies.map(row=>[state.departments.find(value=>value.dept_id===row.department_id)?.dept_name || 'All',
        row.category_id || 'All',row.severity || 'All',row.resolution_hours,row.warning_hours,row.escalation_hours])));
}

async function showManagement(tab){
  managementTab=tab;
  for(const item of managementDialog.querySelectorAll('[data-management]')) item.setAttribute('aria-pressed',String(item.dataset.management===tab));
  managementMessage.textContent='Loading…';
  managementOutput.replaceChildren();
  try{
    if(tab==='reports'){reportForm();return;}
    if(tab==='audit') await loadAudit();
    if(tab==='policies') await loadPolicies();
    if(tab==='health'){
      const health=await request('/api/staff/platform-health');
      managementOutput.replaceChildren(node('h3','Database '+health.database),node('p','Interrupted SMS jobs: '+health.interrupted_sms),
        node('h3','SMS queue'),managementTable(['Status','Messages'],health.sms.map(row=>[row.status,row.total])),
        node('h3','Triage in the last 24 hours'),managementTable(['Status','Reports','Avg provider ms'],health.triage.map(row=>[row.status,row.total,row.average_latency_ms])));
    }
    managementMessage.textContent='';
  }catch(error){managementMessage.textContent=error.message;}
}

element('management-open').addEventListener('click',()=>{
  const platform=state.actor.role==='platform_admin';
  const admin=state.actor.role==='super_admin';
  for(const item of managementDialog.querySelectorAll('[data-management]')){
    item.hidden=platform ? item.dataset.management!=='health' :
      ['policies','health'].includes(item.dataset.management) && !admin;
    item.onclick=()=>showManagement(item.dataset.management);
  }
  managementDialog.showModal();
  showManagement(platform ? 'health' : managementTab);
});
element('management-close').addEventListener('click',()=>managementDialog.close());
