'use strict';

fetch('/api/demo').then(response=>response.json()).then(({enabled,url})=>{
  for(const demoLink of document.querySelectorAll('[data-demo-link]')){
    if(enabled || url){
      demoLink.href = enabled ? '/demo' : url;
      demoLink.hidden = false;
    }
  }
  if(!enabled || location.pathname==='/demo') return;
  const banner=document.createElement('aside');
  banner.style.cssText='padding:9px 16px;background:#e8f5dd;color:#1d3c31;font:600 14px system-ui;text-align:center';
  banner.append('Demo · synthetic records only · ');
  const link=document.createElement('a');
  link.href='/demo';
  link.style.color='inherit';
  link.textContent='Switch demo role';
  banner.append(link);
  if(location.pathname.endsWith('citizen-app.html')){
    const label=document.createElement('label');
    label.style.marginLeft='10px';
    label.textContent='Triage ';
    const mode=document.createElement('select');
    mode.id='demo-provider';
    mode.append(new Option('Simulated Gemini','simulated'),new Option('Provider outage','outage'));
    label.append(mode);
    banner.append(label);
  }
  document.body.prepend(banner);
}).catch(()=>{});
