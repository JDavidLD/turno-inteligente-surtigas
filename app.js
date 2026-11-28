const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let state, setup = false, tab = 'overview';
const offices = ['Cartagena','Turbaco','Magangué','Mompox','Carmen de Bolivar','Monteria','Cereté','Lorica','Sahagún','Planeta Rica','Caucasia','Sincelejo','Corozal','Tolú'];
const time = i => { const m = 450 + i*30; return `${String(Math.floor(m/60)).padStart(2,'0')}:${String(m%60).padStart(2,'0')}`; };
function notice(message, error=false){ $('#notice').textContent=message; $('#notice').className='notice'+(error?' error':''); }
async function api(path, body){ const r=await fetch('/api/'+path,{method:body===undefined?'GET':'POST',headers:body===undefined?{}:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)}); const d=await r.json(); if(!r.ok) throw Error(d.error||'Error del servidor'); return d; }
async function refresh(){ state=await api('state'); $('#auth').classList.add('hidden'); $('#main').classList.remove('hidden'); $('#logout').classList.remove('hidden'); document.querySelectorAll('.coord').forEach(x=>x.classList.toggle('hidden',state.user.role!=='coordinador')); if(state.user.role!=='coordinador' && ['people','operations'].includes(tab)) tab='overview'; render(); renderPlanning(); }
function select(el, pairs, selected){ el.innerHTML=pairs.map(([v,t])=>`<option value="${esc(v)}">${esc(t)}</option>`).join(''); if(selected && pairs.some(x=>x[0]===selected)) el.value=selected; }
function render(){ document.querySelectorAll('.view').forEach(x=>x.classList.toggle('hidden',x.id!==tab)); document.querySelectorAll('.tabs button').forEach(x=>x.classList.toggle('active',x.dataset.tab===tab)); const imp=state.import; $('#importStatus').innerHTML=imp?`<p><strong>${esc(imp.source_name)}</strong></p><p>${esc(imp.rows_count)} turnos · ${esc(imp.offices)} oficinas · ${esc(imp.first_date)} a ${esc(imp.last_date)}</p><p class="small">Cargado: ${esc(imp.imported_at)}</p>`:'Todavía no hay una exportación cargada.'; $('#notifications').classList.toggle('hidden',!state.notifications.length); $('#notificationList').innerHTML=state.notifications.map(x=>`<p>${esc(x.message)} <span class="small muted">${esc(x.created_at)}</span></p>`).join(''); renderSchedule(); $('#historyView').innerHTML=state.user.role==='coordinador'?`<div class="tablewrap"><table><thead><tr><th>Fecha</th><th>Usuario</th><th>Acción</th><th>Detalle</th></tr></thead><tbody>${state.decisions.map(x=>`<tr><td>${esc(x.at)}</td><td>${esc(x.username)}</td><td>${esc(x.action)}</td><td>${esc(x.detail)}</td></tr>`).join('')}</tbody></table></div>`:'Las publicaciones aparecen en Programación al iniciar sesión.'; $('#usersView').innerHTML=state.user.role==='coordinador'?`<p class="small muted">Cuentas creadas: ${state.users.map(x=>esc(x.username)+' ('+esc(x.advisor||x.role)+')').join(', ')}</p>`:''; }
function renderSchedule(){ const prev=$('#day').value; select($('#day'),state.schedules.map(x=>[x.day,x.day+' · '+x.status]),prev); const item=state.schedules.find(x=>x.day===$('#day').value); if(!item){ $('#scheduleView').innerHTML='<p class="muted">Aún no hay una malla disponible para su cuenta.</p>'; $('#scheduleMeta').textContent=''; $('#editControls').classList.add('hidden'); $('#publish').classList.add('hidden'); return; } const prevAdvisor=$('#advisor').value; select($('#advisor'),Object.keys(item.plan).map(x=>[x,x+' · '+item.plan[x].base]),prevAdvisor); const advisor=state.user.role==='coordinador'?$('#advisor').value:state.user.advisor; const record=item.plan[advisor]; $('#scheduleMeta').innerHTML=`<span class="tag ${item.status==='borrador'?'draft':''}">${esc(item.status)}</span> · ${esc(item.day)} · actualizado ${esc(item.updated_at)}`; $('#scheduleView').innerHTML=record?`<h3>${esc(advisor)} · base ${esc(record.base)}</h3><div class="slots">${record.slots.map((o,i)=>`<div class="slot ${o?"":"break"}"><b>${time(i)}–${time(i+1)}</b><span>${esc(o||'Almuerzo / descanso')}</span></div>`).join('')}</div>`:''; const editable=state.user.role==='coordinador'&&item.status==='borrador'; $('#editControls').classList.toggle('hidden',!editable); $('#publish').classList.toggle('hidden',!editable); if(editable){select($('#slot'),record.slots.map((_,i)=>[String(i),time(i)]));select($('#office'),[['','Descanso / almuerzo'],...offices.map(o=>[o,o])],record.slots[0]);} }
async function run(action){try{await action();}catch(e){notice(e.message,true)}}
async function bootstrap(){const b=await api('bootstrap');setup=b.setup_needed;$('#authTitle').textContent=setup?'Crear cuenta de coordinador':'Iniciar sesión';$('#authHelp').textContent=setup?'Primer uso: cree una contraseña de al menos 6 caracteres. En Render introduzca también la clave de instalación.':'Use la cuenta creada por el coordinador.';$('#password').minLength=setup?6:0;$('#setupTokenField').classList.toggle('hidden',!setup);$('#authForm').classList.remove('hidden');try{await refresh()}catch(e){$('#auth').classList.remove('hidden')}}
$('#authForm').onsubmit=e=>{e.preventDefault();run(async()=>{await api(setup?'setup':'login',{username:$('#username').value,password:$('#password').value,setup_token:setup?$('#setupToken').value:undefined});if(setup){setup=false;$('#password').minLength=0;$('#setupTokenField').classList.add('hidden');$('#setupToken').value='';$('#authTitle').textContent='Iniciar sesión';$('#authHelp').textContent='Use la cuenta que acaba de crear.';notice('Cuenta creada. Ahora inicie sesión.');}else{notice('Sesión iniciada.');await refresh()}$('#password').value='';});};
$('#showPassword').onclick=()=>{const field=$('#password');field.type=field.type==='password'?'text':'password';$('#showPassword').textContent=field.type==='password'?'Mostrar':'Ocultar'};
$('#logout').onclick=()=>run(async()=>{await api('logout',{});location.reload()});
$('#markRead').onclick=()=>run(async()=>{await api('read-notifications',{});await refresh()});
document.querySelectorAll('.tabs button').forEach(x=>x.onclick=()=>{tab=x.dataset.tab;render();if(tab==='operations'&&state.user.role==='coordinador')renderDashboard();});
$('#day').onchange=renderSchedule;$('#advisor').onchange=renderSchedule;$('#slot').onchange=()=>{const item=state.schedules.find(x=>x.day===$('#day').value),a=$('#advisor').value;$('#office').value=item.plan[a].slots[+$('#slot').value]};
function uploadStatus(kind,title,detail){const box=$('#uploadStatus');box.className='upload-status '+kind;$('#uploadStatusTitle').textContent=title;$('#uploadStatusDetail').textContent=detail;}
function uploadToast(message,error=false){$('#uploadToastText').textContent=message;$('#uploadToast').className='upload-toast'+(error?' error':'');}
$('#closeUploadToast').onclick=()=>$('#uploadToast').classList.add('hidden');
$('#uploadForm').onsubmit=async e=>{
  e.preventDefault();
  const f=$('#excel').files[0];
  if(!f||f.size>15*1024*1024){uploadStatus('error','Archivo no válido','Seleccione un Excel .xlsx de hasta 15 MB.');return;}
  const button=$('#uploadBtn'),start=performance.now();
  button.disabled=true;
  button.textContent='Procesando archivo…';
  $('#uploadToast').classList.add('hidden');
  let timer;
  try{
    uploadStatus('loading','Leyendo '+f.name,'Preparando la exportación…');
    const data=await new Promise((resolve,reject)=>{const r=new FileReader();r.onload=()=>resolve(String(r.result).split(',')[1]);r.onerror=()=>reject(Error('No se pudo leer el archivo.'));r.readAsDataURL(f)});
    const {job}=await api('upload',{name:f.name,data});
    let seconds=0,phase='Procesando el Excel en el servidor…';
    uploadStatus('loading','Procesando exportación',phase);
    timer=setInterval(()=>{$('#uploadStatusDetail').textContent=`${phase} Tiempo transcurrido: ${++seconds} s.`},1000);
    let result;
    while(!result){
      await new Promise(resolve=>setTimeout(resolve,2500));
      const status=await api('job?id='+encodeURIComponent(job));
      if(status.estado==='error')throw Error(status.error||'No se pudo procesar el Excel.');
      if(status.estado==='listo'){result=status.resultado;break;}
      phase=status.paso||phase;
      $('#uploadStatusDetail').textContent=`${phase} Tiempo transcurrido: ${seconds} s.`;
    }
    clearInterval(timer);timer=null;
    await refresh();tab='schedule';render();
    const elapsed=Math.round((performance.now()-start)/1000);
    const warning=result.solver.startsWith('SIN_OPTIMIZAR')?' Malla base sin optimizar: revísela antes de publicar.':'';
    const message=`Archivo cargado: ${result.rows_count} turnos, ${result.offices} oficinas. Borrador del ${result.day} listo para ${result.advisors} asesores (${elapsed} s).${warning}`;
    uploadStatus('success','Carga completada',message);uploadToast(message);notice(message);
    $('#excel').value='';window.scrollTo({top:0,behavior:'smooth'});
  }catch(err){const message=err?.message||'No se pudo procesar el archivo.';uploadStatus('error','No se completó la carga',message);uploadToast('No se completó la carga: '+message,true);notice(message,true);}
  finally{if(timer)clearInterval(timer);button.disabled=false;button.textContent='Procesar y proponer malla';}
};
$('#saveEdit').onclick=()=>run(async()=>{await api('edit',{day:$('#day').value,advisor:$('#advisor').value,slot:+$('#slot').value,office:$('#office').value});await refresh();notice('Ajuste guardado y registrado.')});
$('#publish').onclick=()=>run(async()=>{await api('publish',{day:$('#day').value});await refresh();notice('Malla publicada. Los colaboradores asociados podrán verla al iniciar sesión.')});
$('#userForm').onsubmit=e=>{e.preventDefault();run(async()=>{await api('users',{username:$('#newUser').value,advisor:$('#newAdvisor').value,password:$('#newPassword').value});e.target.reset();await refresh();notice('Cuenta creada.')})};
bootstrap().catch(e=>notice(e.message,true));

