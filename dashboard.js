let dashboardTimer = null;
function renderPlanning(){
  if(state.user.role!=='coordinador')return;
  const d=state.dashboard, previous=$('#planDate').value;
  const today=new Date().toLocaleDateString('en-CA');
  const dates=d?Object.keys(d.future):[];
  const preferred=dates.find(day=>day>=today)||d?.forecast_day;
  select($('#planDate'),dates.map(day=>[day,day]),previous||preferred);
  const age=state.import?.last_date?Math.floor((new Date(today+'T12:00:00')-new Date(state.import.last_date+'T12:00:00'))/86400000):0;
  $('#planFreshness').textContent=age>14?`El último dato es del ${state.import.last_date} (${age} días de antigüedad). Puede generar un escenario para hoy o mañana, pero confirme la dotación y la demanda antes de usarlo.`:'Pronóstico calculado con la exportación más reciente cargada.';
  const current=$('#planDate').value;
  const weekday=current?new Date(current+'T12:00:00').getDay():1;
  const codes=d?d.availability[String((weekday+6)%7)]||[]:[];
  select($('#planAbsent'),codes.map(code=>[code,code+' · '+d.roster[code]]));
  $('#generatePlan').disabled=!current;
}
$('#planDate').addEventListener('change',renderPlanning);
$('#generatePlan').addEventListener('click',()=>run(async()=>{
  const day=$('#planDate').value,absent=[...$('#planAbsent').selectedOptions].map(o=>o.value);
  $('#generatePlan').disabled=true;notice('Calculando la malla para '+day+'…');
  try{const result=await api('plan',{day,absent});await refresh();$('#day').value=day;renderSchedule();notice(`Borrador para ${day}: ${result.advisors} asesores, estado ${result.solver}.`)}
  finally{$('#generatePlan').disabled=false}
}));
const fmt = n => Number(n).toLocaleString('es-CO');
const fmt1 = n => Number(n).toLocaleString('es-CO',{minimumFractionDigits:1,maximumFractionDigits:1});
const total = a => a.reduce((s,n)=>s+n,0);
const statusFor = (wait, served, queue, staff) => {
  if (!served) return queue && !staff ? ['rojo','Sin asesor'] : ['','Sin dato'];
  if (wait >= 30) return ['rojo','Rojo'];
  if (wait >= 15) return ['amarillo','Amarillo'];
  return ['verde','Verde'];
};
function renderDashboard() {
  const data = state.dashboard;
  if (!data || !data.days.length) {
    $('#opSource').textContent='Cargue una exportación de Digiturno en Resumen para generar el tablero detallado.';
    $('#opControls').classList.add('hidden'); $('#opTimeline').classList.add('hidden');
    $('#opDetails').classList.add('hidden'); $('#opMetrics').innerHTML=''; return;
  }
  const dayValue=$('#opDay').value, officeValue=$('#opOffice').value;
  select($('#opDay'),data.days.map(d=>[d.date,d.date]),dayValue);
  select($('#opOffice'),Object.keys(data.days[0].offices).map(o=>[o,o]),officeValue);
  $('#opControls').classList.remove('hidden'); $('#opTimeline').classList.remove('hidden'); $('#opDetails').classList.remove('hidden');
  $('#opSource').textContent=`Fuente: ${state.import.source_name} · ${state.import.first_date} a ${state.import.last_date} · importado ${state.import.imported_at}. El reloj reproduce el histórico del Excel cargado.`;
  const day=data.days.find(d=>d.date===$('#opDay').value), office=$('#opOffice').value;
  $('#opTime').max=day.slots-1;
  if (+$('#opTime').value>=day.slots) $('#opTime').value=day.slots-1;
  const k=+$('#opTime').value, rows=Object.entries(day.offices).map(([name,v])=>({name,...v}));
  $('#opClock').textContent=data.slot_labels[k];
  const arrived=rows.reduce((s,r)=>s+total(r.arrivals.slice(0,k+1)),0);
  const queue=rows.reduce((s,r)=>s+r.queue[k],0), staff=rows.reduce((s,r)=>s+r.staff[k],0);
  const dayTurnos=rows.reduce((s,r)=>s+r.total,0), abandon=rows.reduce((s,r)=>s+total(r.abandoned),0);
  $('#opMetrics').innerHTML=[
    [fmt(arrived),'llegadas acumuladas hasta esta franja'],[fmt(queue),'personas aún en espera al inicio de la franja'],
    [fmt(staff),'asesores observados atendiendo'],[fmt(dayTurnos),'llegadas del día (sin cancelados)'],
    [fmt(abandon),'abandonos registrados en el día'],[fmt1(data.summary.mean_wait)+' min','espera media del reporte (atendidos)']
  ].map(([value,label])=>`<div class="metric"><strong>${value}</strong><span>${label}</span></div>`).join('');
  rows.sort((a,b)=>b.queue[k]-a.queue[k]||b.arrivals[k]-a.arrivals[k]);
  $('#opTable').innerHTML='<table><thead><tr><th>Oficina</th><th>Estado</th><th>Llegadas franja</th><th>En espera</th><th>Asesores observados</th><th>Espera de atendidos</th><th>Abandonos franja</th></tr></thead><tbody>'+
    rows.map(r=>{const [color,label]=statusFor(r.wait[k],r.served_slots[k],r.queue[k],r.staff[k]);return `<tr><td>${esc(r.name)}</td><td><span class="status ${color}">${label}</span></td><td>${fmt(r.arrivals[k])}</td><td>${fmt(r.queue[k])}</td><td>${fmt(r.staff[k])}</td><td>${r.served_slots[k]?fmt1(r.wait[k])+' min':'—'}</td><td>${fmt(r.abandoned[k])}</td></tr>`}).join('')+'</tbody></table>';
  const detail=day.offices[office], max=Math.max(1,...detail.arrivals);
  $('#opChartTitle').textContent=`Llegadas por franja · ${office}`;
  $('#opChart').innerHTML=detail.arrivals.map((n,i)=>`<div class="${i===k?'active':''}" style="height:${Math.max(2,n/max*100)}%" title="${data.slot_labels[i]}: ${n} llegadas" aria-label="${data.slot_labels[i]}: ${n} llegadas"></div>`).join('');
  $('#opChartLabels').innerHTML=`<span>${data.slot_labels[0]}</span><span>${data.slot_labels[Math.floor((day.slots-1)/2)]}</span><span>${data.slot_labels[day.slots-1]}</span>`;
  $('#opOfficeDetail').textContent=`${fmt(detail.total)} llegadas en el día; ${fmt(detail.served)} atendidas. Espera media de atendidos: ${fmt1(detail.mean_wait)} min. En ${data.slot_labels[k]}: ${fmt(detail.arrivals[k])} llegadas, ${fmt(detail.queue[k])} en espera.`;
  $('#opForecastTitle').textContent=`Próximo día hábil propuesto: ${data.forecast_day}`;
  const f=Object.entries(data.forecast).map(([name,slots])=>({name,n:total(slots)})).sort((a,b)=>b.n-a.n);
  $('#opForecast').innerHTML='<table><thead><tr><th>Oficina</th><th>Clientes previstos</th></tr></thead><tbody>'+f.map(r=>`<tr><td>${esc(r.name)}</td><td>${fmt1(r.n)}</td></tr>`).join('')+'</tbody></table>';
}
$('#opDay').addEventListener('change',()=>{$('#opTime').value=0;renderDashboard()});
$('#opOffice').addEventListener('change',renderDashboard);
$('#opTime').addEventListener('input',renderDashboard);
$('#opPlay').addEventListener('click',()=>{
  if(dashboardTimer){clearInterval(dashboardTimer);dashboardTimer=null;$('#opPlay').textContent='Reproducir';return;}
  if(!state.dashboard)return;
  if(+$('#opTime').value>=+$('#opTime').max)$('#opTime').value=0;
  $('#opPlay').textContent='Pausar';renderDashboard();
  dashboardTimer=setInterval(()=>{const next=+$('#opTime').value+1;if(next>+$('#opTime').max){clearInterval(dashboardTimer);dashboardTimer=null;$('#opPlay').textContent='Reproducir';return;}$('#opTime').value=next;renderDashboard()},600);
});
