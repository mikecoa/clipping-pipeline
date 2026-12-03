import {createClient} from 'https://esm.sh/@supabase/supabase-js@2.57.0';

const $ = id => document.getElementById(id);
let supabase, events = [], week = weekStart(new Date());
const message = text => {$('message').textContent = text;};

function weekStart(date) {
  const start = new Date(date.getFullYear(), date.getMonth(), date.getDate());
  start.setDate(start.getDate() - ((start.getDay() + 6) % 7));
  return start;
}
function addDays(date, n) {const out = new Date(date); out.setDate(out.getDate() + n); return out;}
function dateKey(date) {return `${date.getFullYear()}-${String(date.getMonth()+1).padStart(2,'0')}-${String(date.getDate()).padStart(2,'0')}`;}
function renderCalendar() {
  const end = addDays(week, 6);
  $('week-label').textContent = `${week.toLocaleDateString(undefined,{month:'short',day:'numeric'})} – ${end.toLocaleDateString(undefined,{month:'short',day:'numeric',year:'numeric'})}`;
  const cells = new Map();
  for (const event of events) {
    const when = new Date(event.when);
    if (Number.isNaN(when.getTime())) continue;
    const key = `${dateKey(when)}:${when.getHours()}`;
    if (!cells.has(key)) cells.set(key, []);
    cells.get(key).push({event, when});
  }
  const grid = $('calendar'); grid.replaceChildren();
  const corner = document.createElement('div'); corner.className = 'head'; corner.textContent = 'Time'; grid.append(corner);
  for (let day=0; day<7; day++) {
    const head = document.createElement('div'); head.className = 'head';
    head.textContent = addDays(week,day).toLocaleDateString(undefined,{weekday:'short',month:'short',day:'numeric'}); grid.append(head);
  }
  let visible = 0;
  for (let hour=0;hour<24;hour++) {
    const label = document.createElement('div');label.className='hour';label.textContent=`${String(hour).padStart(2,'0')}:00`;grid.append(label);
    for (let day=0;day<7;day++) {
      const slot = document.createElement('div');slot.className='slot';
      for (const {event,when} of cells.get(`${dateKey(addDays(week,day))}:${hour}`) || []) {
        visible++;const card=document.createElement('div');card.className='event';
        const title=document.createElement('span');title.textContent=event.title || 'Clip';card.append(title);
        const detail=document.createElement('small');detail.textContent=`${when.toLocaleTimeString(undefined,{hour:'2-digit',minute:'2-digit'})} · ${event.channel || ''}`;card.append(detail);slot.append(card);
      }
      grid.append(slot);
    }
  }
  $('calendar-empty').classList.toggle('hidden', visible > 0);
}
function renderStats(records) {
  const rows = [];
  for (const [clipId, posts] of Object.entries(records)) {
    for (const post of Object.values(posts || {})) rows.push({clipId, ...post});
  }
  rows.sort((a,b)=>(Number(b.views)||0)-(Number(a.views)||0));
  const target=$('stats');target.replaceChildren();
  if (!rows.length) {target.textContent='No connected channel results yet.';return;}
  const table=document.createElement('table');
  const header=document.createElement('tr');
  for (const name of ['Clip','Platform','Views','Likes','Updated']) {const th=document.createElement('th');th.textContent=name;header.append(th);} table.append(header);
  for (const row of rows.slice(0,30)) {
    const tr=document.createElement('tr');
    for (const value of [row.clipId,row.platform || '—',Number(row.views||0).toLocaleString(),Number(row.likes||0).toLocaleString(),row.fetched ? new Date(row.fetched*1000).toLocaleDateString() : '—']) {const td=document.createElement('td');td.textContent=value;tr.append(td);} table.append(tr);
  }
  target.append(table);
}
function renderList(id, records, columns, getCells, emptyText) {
  const target=$(id);target.replaceChildren();
  if (!records.length) {target.textContent=emptyText;return;}
  const table=document.createElement('table');const header=document.createElement('tr');
  for (const name of columns) {const th=document.createElement('th');th.textContent=name;header.append(th);}table.append(header);
  for (const record of records) {const tr=document.createElement('tr');for (const value of getCells(record)) {const td=document.createElement('td');td.textContent=value;tr.append(td);}table.append(tr);}
  target.append(table);
}
async function loadDashboard() {
  const [calendar,stats,clips,edits]=await Promise.all(['calendar','stats','clips','edits'].map(loadCollection));
  events=calendar.map(row=>row.data);renderCalendar();
  renderStats(Object.fromEntries(stats.map(row=>[row.record_key,row.data])));
  // The PC marks rows whose video file it no longer has with on_pc "0".
  // Batch = the clip file's parent folder (one folder per source video).
  const folder=row=>(row.file||'').split(/[\\/]/).slice(-2,-1)[0]||'—';
  renderList('clips',clips.map(row=>row.data).filter(row=>row.on_pc!=='0').sort((a,b)=>(b.video_date||'').localeCompare(a.video_date||'')||folder(a).localeCompare(folder(b))||(a.file||'').localeCompare(b.file||'')),
    ['Clip','Folder','Channel','Source date','Duration','Status'],
    row=>[row.caption||row.clip_id,folder(row),row.channel||'—',row.video_date||'—',row.duration_s?`${row.duration_s}s`:'—',row.status||'—'],'No finished clips yet.');
  renderList('edits',edits.map(row=>row.data).sort((a,b)=>(b.saved||0)-(a.saved||0)),
    ['Name','Saved'],row=>[row.name||'Edit',row.saved?new Date(row.saved*1000).toLocaleString():'—'],'No saved edits yet.');
}
async function loadCollection(collection) {
  const rows=[];
  for (let offset=0;;offset+=1000) {
    const {data,error}=await supabase.from('app_records').select('record_key,data').eq('collection',collection).range(offset,offset+999);
    if(error)throw error;
    rows.push(...data);
    if(data.length<1000)return rows;
  }
}
async function updateSession() {
  const {data:{session}}=await supabase.auth.getSession();
  $('login').classList.toggle('hidden',!!session);$('dashboard').classList.toggle('hidden',!session);$('signout').classList.toggle('hidden',!session);
  if (session) await loadDashboard();
}
async function start() {
  try {
    const response=await fetch('/api/config',{cache:'no-store'});const config=await response.json();
    if (!response.ok) throw new Error(config.error || 'Configuration unavailable');
    supabase=createClient(config.url,config.anonKey);
    await updateSession();
    supabase.auth.onAuthStateChange(()=>{setTimeout(()=>updateSession().catch(error=>message(error.message)),0);});
  } catch(error) {message(error.message);}
}
$('login-form').addEventListener('submit',async event=>{event.preventDefault();try {const {error}=await supabase.auth.signInWithOtp({email:$('email').value.trim(),options:{emailRedirectTo:location.origin}});if(error)throw error;message('Check your email for a sign-in link.');}catch(error){message(error.message);}});
$('signout').addEventListener('click',async()=>{await supabase.auth.signOut();message('Signed out.');});
$('previous').addEventListener('click',()=>{week=addDays(week,-7);renderCalendar();});
$('next').addEventListener('click',()=>{week=addDays(week,7);renderCalendar();});
$('today').addEventListener('click',()=>{week=weekStart(new Date());renderCalendar();});
start();
