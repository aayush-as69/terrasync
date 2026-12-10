'use strict';

for(const button of document.querySelectorAll('[data-role]')){
  button.addEventListener('click',async ()=>{
    try{
      button.disabled=true;
      const result = await fetch('/api/demo/session', {
        method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({role:button.dataset.role})
      });
      const body=await result.json();
      if(!result.ok) throw new Error(body.error || 'Could not open this role.');
      location.href=body.url;
    }catch(error){
      document.getElementById('demo-message').textContent=error.message;
      button.disabled=false;
    }
  });
}
