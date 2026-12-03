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
// Finished clips as a tree: channel › batch folder (one per source video) › clips.
function renderClipTree(rows) {
  const target=$('clips');target.replaceChildren();
  if (!rows.length) {target.textContent='No finished clips yet.';return;}
  const parts=row=>(row.file||'').split(/[\\/]/);
  const folderOf=row=>parts(row).slice(-2,-1)[0]||row.video_title||'Other clips';
  const startOf=row=>{const at=(row.clip_id||'').split('@')[1]||'';return /^\d+$/.test(at)?Number(at):Infinity;};
  const channels=new Map();
  for (const row of rows) {
    const channel=row.channel||'Unknown channel', folder=folderOf(row);
    if (!channels.has(channel)) channels.set(channel,new Map());
    const folders=channels.get(channel);
    if (!folders.has(folder)) folders.set(folder,{date:row.video_date||'',clips:[]});
    folders.get(folder).clips.push(row);
  }
  const node=(tag,className,text)=>{const el=document.createElement(tag);if (className) el.className=className;if (text!=null) el.textContent=text;return el;};
  const count=n=>`${n} clip${n===1?'':'s'}`;
  let first=true;
  for (const [channel,folders] of [...channels].sort((a,b)=>a[0].localeCompare(b[0]))) {
    const channelBox=node('details','tree-channel');channelBox.open=true;
    const total=[...folders.values()].reduce((n,f)=>n+f.clips.length,0);
    const channelSummary=node('summary');
    channelSummary.append(node('span','tree-name',channel),node('span','muted',count(total)));
    channelBox.append(channelSummary);
    const ordered=[...folders].sort((a,b)=>b[1].date.localeCompare(a[1].date)||b[0].localeCompare(a[0]));
    for (const [folder,info] of ordered) {
      const folderBox=node('details','tree-folder');folderBox.open=first;first=false;
      const summary=node('summary');summary.title=folder;
      summary.append(node('span','tree-name',folder),node('span','muted',count(info.clips.length)));
      const table=document.createElement('table');const header=document.createElement('tr');
      for (const name of ['Clip','Duration','Status']) header.append(node('th',null,name));
      table.append(header);
      for (const clip of info.clips.sort((a,b)=>startOf(a)-startOf(b)||(a.file||'').localeCompare(b.file||''))) {
        const tr=document.createElement('tr');
        for (const value of [clip.caption||clip.clip_id,clip.duration_s?`${clip.duration_s}s`:'—',clip.status||'—']) tr.append(node('td',null,value));
        table.append(tr);
      }
      folderBox.append(summary,table);channelBox.append(folderBox);
    }
    target.append(channelBox);
  }
}
async function loadDashboard() {
  const [calendar,stats,clips,edits]=await Promise.all(['calendar','stats','clips','edits'].map(loadCollection));
  events=calendar.map(row=>row.data);renderCalendar();
  renderStats(Object.fromEntries(stats.map(row=>[row.record_key,row.data])));
  // The PC marks rows whose video file it no longer has with on_pc "0".
  renderClipTree(clips.map(row=>row.data).filter(row=>row.on_pc!=='0'));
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
