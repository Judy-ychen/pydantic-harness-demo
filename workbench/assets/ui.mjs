import {watchWorkbench} from './state.mjs';

const $ = id => document.getElementById(id);
const labels = {
  running:'执行中', cancelling:'正在停止', cancelled:'对话已取消', completed:'已完成',
  waiting:'等待你的回答', failed:'执行失败', interrupted:'进程已中断'
};
let latest = null, workspaceBusy = false, mobile = false;
let annotating = false, previewUrl = '', previewOrigin = '';
let toastTimer;
function toast(message) {
  $('toast').textContent = message;
  $('toast').style.display = 'block';
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $('toast').style.display = 'none', 5000);
}
window.spikeNotice = toast;

$('chat').addEventListener('load', () => {
  if (latest) $('chat').contentWindow.spikeSetTaskState?.(latest);
});
$('historyStart').onclick = () => {
  const doc = $('chat').contentDocument;
  const scroller = doc?.querySelector('[data-radix-scroll-area-viewport]') ||
    [...(doc?.querySelectorAll('*') || [])].find(el =>
      el.scrollHeight > el.clientHeight + 100 && getComputedStyle(el).overflowY === 'auto');
  if (scroller) scroller.scrollTop = 0;
  else toast('历史正在加载，请稍后再试');
};
$('stop').onclick = async () => {
  const stop = $('chat').contentWindow.spikeStop;
  if (!stop) return toast('聊天界面正在加载，请稍后重试');
  await stop(latest);
  refreshIfOffline();
};

async function request(url, options) {
  const response = await fetch(url, options);
  const value = await response.json();
  if (!response.ok) throw Error(value.error || response.status);
  return value;
}
async function control(url, done) {
  if (!latest || workspaceBusy) return;
  workspaceBusy = true;
  renderControls();
  try {
    done(await request(url, {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'}));
  } catch (e) {
    toast(e.message);
  } finally {
    workspaceBusy = false;
    renderControls();
    refreshIfOffline();
  }
}
function connectWorkspace() {
  const previous = previewUrl;
  return control('/spike/preview', result => {
    if (previous && previous === result.preview) showPreview(result.preview);
    const warnings = [];
    if (!result.preview) warnings.push(result.workspace.error || '预览暂不可用，仍可编辑和保存。');
    if (result.view_error) warnings.push('文件列表暂不可用，Git 已保存。');
    if (result.git_sync?.status === 'failed') warnings.push('远端同步失败，请检查保存状态。');
    toast(warnings.join(' ') || '工作区和预览已就绪');
  });
}
$('refresh').onclick = connectWorkspace;
$('connectWorkspace').onclick = connectWorkspace;
$('pauseWorkspace').onclick = () => control('/spike/workspace/pause', result => {
  toast(result.workspace.phase === 'paused' ? '已确认沙箱暂停' : '当前没有已创建的沙箱');
});
$('exportSource').onclick = () => control('/spike/source-export', result => {
  const link = document.createElement('a');
  link.href = result.download;
  link.download = '';
  link.click();
  toast('源码与 Git 历史已导出，版本 ' + result.code_version.slice(0, 12));
});
$('syncGit').onclick = () => control('/spike/git-sync', result => {
  toast(result.git_sync.remote_saved ? '远端版本已确认保存' : '源码已提交，但远端保存未确认；请查看保存状态');
});
function renderControls() {
  renderWorkspace();
  renderGit();
}

function readablePrompt(text){
  return text?.replace(/^【页面上下文】(.+)\n我的问题或修改：/, (match,raw)=>{
    try{
      const value=JSON.parse(raw);
      const items=Array.isArray(value)?value:[value];
      return items.map((t,i)=>'#'+(t.number||i+1)+'「'+(t.text||t.tag)+'」').join(' ')+' ';
    }catch{return match}
  });
}

function showPreview(url){
 resetAnnotation();
 $('openPreview').hidden=$('copyPreview').hidden=!url;
 if(!url){previewUrl=previewOrigin='';$('preview').src='about:blank';$('annotate').disabled=true;return}
 const parsed=new URL(url);if(!['http:','https:'].includes(parsed.protocol))throw Error('预览地址无效');
 const key=JSON.stringify([latest?.workspace?.sandbox_id,parsed.origin,parsed.pathname]);
 if(annotationPreview&&annotationPreview!==key&&references.length){
   references=[];
   $('chat').contentWindow.setPageAnnotation?.(null);
   toast('已切换预览，旧批注已移除。请核对草稿中的编号。');
 }
 annotationPreview=key;
 $('openPreview').href=url;
 previewUrl=url;previewOrigin=parsed.origin;parsed.searchParams.set('v',Date.now());$('preview').src=parsed.href;
}
$('copyPreview').onclick=async()=>{try{await navigator.clipboard.writeText(previewUrl);toast('已复制应用预览地址')}catch{toast('复制失败；右键“单独打开应用”复制链接地址')}};

function renderGit(){
  const g=latest.git_sync||{status:'disabled'};
  const confirmed=g.remote_saved===true;
  $('gitState').textContent=g.status==='disabled'?'GitHub 同步未启用 · 沙箱内可独立保存版本':
    confirmed?'已保存到 GitHub · '+g.branch+' · '+g.remote_head.slice(0,12):
    '远端未确认 · '+(g.local_head?.slice(0,12)||'—')+(g.error_type?' · '+g.error_type:'');
  $('gitHistory').hidden=!confirmed||!g.url;
  if(confirmed&&g.url)$('gitHistory').href=g.url;
  else $('gitHistory').removeAttribute('href');
  $('syncGit').disabled=workspaceBusy||latest.workspace.busy||!!(latest.active&&!latest.active.done)||g.status==='disabled';
}
function showCheckpoints(el,run){
  const records=run.git_checkpoints||[];
  if(records.length){
    const trail=document.createElement('ol');
    trail.className='checkpoints';
    trail.setAttribute('aria-label','沙箱 Git 保存记录');
    for(const item of records){
      const row=document.createElement('li');
      const id=document.createElement('code');
      id.textContent=item.commit.slice(0,9);
      id.title=item.commit;
      const stage=item.stage==='before run'?'开始版本':
        item.stage.startsWith('run ')?'结束时保存':'触发保存的工具 · '+item.stage;
      row.append(stage+' → ',id);
      trail.append(row);
    }
    el.append(trail);
  }
  if(run.stage_save_error){
    const warning=document.createElement('p');
    warning.textContent='有步骤未能保存 Git 版本，请核对本轮文件改动。';
    el.append(warning);
  }
}

function renderWorkspace(){
 const w=latest.workspace,cloud=w.provider==='e2b',busy=workspaceBusy||w.busy||!!(latest.active&&!latest.active.done);
 $('connectWorkspace').hidden=!cloud;$('pauseWorkspace').hidden=!cloud;
 $('connectWorkspace').textContent=w.sandbox_id?'恢复 / 重连沙箱':'连接火山沙箱';
 $('connectWorkspace').disabled=busy||!w.configured;$('pauseWorkspace').disabled=busy||!w.configured||!w.sandbox_id;
 $('exportSource').disabled=busy||(cloud&&!w.ready);$('refresh').disabled=busy||(cloud&&!w.configured);
 const phases={disconnected:'未连接',connecting:'连接中',provisioning:'准备工作区', 'starting-preview':'正在启动预览','preview-error':'预览不可用','connected-empty':'工作区已连接',ready:'已连接',paused:'已暂停',error:'接入失败',stopped:'已停止'};
 $('workspaceState').textContent=(w.maintenance?'维护中，暂不接收新任务 · ':'')+(cloud?'火山 E2B':w.provider==='docker'?'本地 Docker':'本地预览')+' · '+(phases[w.phase]||w.phase)+(w.missing.length?' · 缺少 '+w.missing.join('、'):'')+(w.error?' · '+w.error:'');
 if(w.recovery_required)$('workspaceState').textContent+=' · 后台作业停止尚未确认，请重连沙箱完成清理';
 if(w.view_error)$('workspaceState').textContent+=' · 文件列表暂不可用';
 if(latest.preview&&latest.preview!==previewUrl)showPreview(latest.preview);
 if(!latest.preview&&previewUrl)showPreview(null);
}

$('mobile').onclick=()=>{
  mobile=!mobile;
  $('preview').style.width=mobile?'min(390px,100%)':'100%';
  $('mobile').setAttribute('aria-pressed',String(mobile));
  $('mobile').title=mobile?'恢复桌面尺寸':'手机尺寸';
};
function notifyPreview(type, fields={}){
  if(previewOrigin)$('preview').contentWindow.postMessage({type,...fields},previewOrigin);
}
let references=[], pickRound=0, closingRound=null;
let annotationPreview, annotationRevision=0;
function annotationLabel(){
  const count=references.length?' · '+references.length:'';
  $('annotate').querySelector('span').textContent=(annotating?'完成选择':'点选批注')+count;
}
function annotationMode(enabled){
  // Messages from the iframe arrive in order, but textarea focus may run
  // before its final click. Keep that round open until the preview replies.
  if(enabled)pickRound++;
  if(!enabled&&annotating){
    const round=closingRound=pickRound;
    setTimeout(()=>{if(closingRound===round)closingRound=null},1000);
  }
  annotating=enabled;
  $('annotate').setAttribute('aria-pressed',String(enabled));
  annotationLabel();
  $('annotationHelp').hidden=!enabled;
  notifyPreview('spike-annotation-mode',{enabled,round:pickRound});
}
let helloTimer;
function resetAnnotation(){
  clearTimeout(helloTimer);
  // A reload replaces the iframe, not the draft. Recheck its references
  // against the new document before allowing the instruction to be sent.
  annotationRevision++;
  $('chat').contentWindow.setPageAnnotationStatus?.(null);
  annotationMode(false);
  closingRound=null;
  $('annotate').disabled=true;
  $('annotate').querySelector('span').textContent='点选批注';
  $('annotate').title='等待支持批注的预览页面';
}
function connectPicker(attempt=0){
  if(!previewOrigin||!$('annotate').disabled)return;
  if(attempt===6){
    $('annotate').querySelector('span').textContent='批注未连接';
    $('annotate').title='预览页未响应。旧工作区需先接入批注组件，详见 README。';
    return;
  }
  notifyPreview('spike-annotation-hello');
  helloTimer=setTimeout(()=>connectPicker(attempt+1),250*(attempt+1));
}
function sendAnnotations(){
  notifyPreview('spike-annotation-list',{items:references,revision:++annotationRevision});
}
window.spikeSetAnnotations=items=>{
  references=items;
  if(!$('annotate').disabled){
    annotationLabel();
    sendAnnotations();
  }
};
window.spikeCancelPicking=()=>{if(annotating)annotationMode(false)};
function finishPicking(){
  if(!annotating)return;
  annotationMode(false);
  if(references.length){
    $('chat').contentDocument?.querySelector('textarea')?.focus();
    if(matchMedia('(max-width:900px)').matches)$('chat').scrollIntoView({block:'end'});
  }
}
$('annotate').onclick=()=>annotating?finishPicking():annotationMode(true);
document.addEventListener('keydown',e=>{if(e.key==='Escape')finishPicking()});
$('preview').addEventListener('load',()=>{
  resetAnnotation();
  connectPicker();
});

window.addEventListener('message',e=>{
  if(!previewOrigin||e.origin!==previewOrigin||e.source!==$('preview').contentWindow)return;
  const d=e.data;
  if(d?.type==='spike-annotation-init')return notifyPreview('spike-annotation-hello');
  if(d?.type==='spike-annotation-ready'){
    clearTimeout(helloTimer);
    if(!d.multi){
      $('annotate').disabled=true;
      $('annotate').querySelector('span').textContent='需更新批注组件';
      $('annotate').title='该工作区使用了旧版组件。请按 README 更新预览中的批注组件。';
      return;
    }
    annotationLabel();
    $('annotate').disabled=false;
    $('annotate').title='点选多个元素，完成后一起发给助手';
    // Old multi-pick previews can accept new picks, but cannot verify a reload.
    if(!d.validation)$('chat').contentWindow.setPageAnnotationStatus?.(references);
    sendAnnotations();
    notifyPreview('spike-annotation-mode',{enabled:annotating,round:pickRound});
    return;
  }
  if(d?.type==='spike-annotation-validation'){
    if(d.revision===annotationRevision&&Array.isArray(d.invalid)){
      // Numbers are local to one draft. Keep the actual picks in the chat.
      const invalid=references.filter(item=>d.invalid.includes(item.number));
      $('chat').contentWindow.setPageAnnotationStatus?.(invalid);
    }
    return;
  }
  if(d?.type==='spike-annotation-closed'){
    if(d.round===closingRound)closingRound=null;
    return;
  }
  if(d?.type==='spike-annotation-uncertain'){
    toast('页面内容已变化，无法确认批注位置。请移除对应批注后重新点选。');
    return;
  }
  const finishing=d?.type==='spike-selection'&&closingRound!==null&&d.round===closingRound;
  if(!finishing&&(!annotating||d?.round!==pickRound))return;
  if(d?.type==='spike-annotation-mode'&&d.enabled===false)return finishPicking();
  if(d?.type!=='spike-selection')return;
  const attach=$('chat').contentWindow.setPageAnnotation;
  const valid=typeof d.tag==='string'&&/^[a-z][a-z0-9-]{0,31}$/.test(d.tag)
    &&typeof d.text==='string'&&typeof d.selector==='string'&&d.selector.length>0
    &&typeof d.path==='string'&&d.path.startsWith('/');
  if(!valid||!attach){
    return toast(valid?'对话正在加载，请稍后重新点选':'无法识别该元素，请重新点选');
  }
  const clean=(s,n)=>s.replace(/[\x00-\x1f\x7f]/g,' ').trim().slice(0,n);
  attach({tag:d.tag,text:clean(d.text,96),selector:clean(d.selector,512),path:clean(d.path.split(/[?#]/)[0],256)});
});

const transcriptPanel = $('transcript').parentElement;
document.querySelectorAll('[data-view]').forEach(button => {
  button.onclick = () => {
    window.spikeCancelPicking();
    document.querySelectorAll('[data-view]').forEach(b => b.setAttribute('aria-selected', String(b === button)));
    document.querySelectorAll('.view').forEach(v => v.classList.toggle('active', v.id === button.dataset.view));
    if (button.dataset.view === 'filesView') loadFile();
    if (button.dataset.view === 'runsView') loadTranscript();
  };
});
function openLinkedCode() {
  if (location.hash !== '#code' || !latest) return;
  if (latest.files.includes('app/page.jsx')) $('fileList').value = 'app/page.jsx';
  document.querySelector('[data-view="filesView"]').click();
}
window.addEventListener('hashchange', openLinkedCode);

let fileRead = 0, transcriptRead = 0;
$('fileList').onchange = loadFile;
async function loadFile() {
  const name = $('fileList').value;
  const read = ++fileRead;
  if (!name) {
    $('fileText').textContent = latest.workspace.view_error
      ? '未能刷新文件列表。请检查工作区连接或文本视图大小限制，再刷新预览。'
      : '暂无文件';
    return;
  }
  try {
    const data = await request('/spike/file?name=' + encodeURIComponent(name));
    if (read === fileRead) $('fileText').textContent = data.text;
  } catch (e) {
    if (read === fileRead) $('fileText').textContent = e.message;
  }
}
function updateFiles(changed) {
  const list = $('fileList');
  if (changed) {
    const previous = list.value;
    list.replaceChildren(...latest.files.map(name => new Option(name, name)));
    if (latest.files.includes(previous)) list.value = previous;
    $('statDetail').textContent = ' · ' + latest.files.length + ' 个文件';
  }
  if ($('filesView').classList.contains('active')) loadFile();
}

transcriptPanel.ontoggle = loadTranscript;
async function loadTranscript() {
  if (!transcriptPanel.open || !$('runsView').classList.contains('active')) return;
  const read = ++transcriptRead;
  try {
    const messages = await request('/spike/transcript');
    if (read !== transcriptRead) return;
    const lines = messages.map(m => {
      const text = typeof m.content === 'string' ? m.content :
        (m.content || []).filter(p => p.type === 'text').map(p => p.text).join('\n');
      return text && m.role.toUpperCase() + '\n' + text;
    });
    $('transcript').textContent = lines.filter(Boolean).join('\n\n') || '尚无消息';
  } catch (e) {
    if (read === transcriptRead) $('transcript').textContent = e.message;
  }
}

function paragraph(el, text) {
  const p = document.createElement('p');
  p.textContent = text;
  el.append(p);
  return p;
}
function runRow(run) {
  const el = document.createElement('div');
  el.className = 'run';
  el.id = 'run-' + run.id;
  el.dataset.version = run.code_version || '';
  const title = document.createElement('strong');
  const label = saving(run) ? '正在保存最终版本' :
    run.status === 'waiting' ? '本轮已提出追问' : labels[run.status] || run.status;
  title.textContent = label + ' · ' + new Date(run.started * 1000).toLocaleTimeString();
  el.append(title);
  paragraph(el, readablePrompt(run.prompt));
  const metrics = paragraph(el, '');
  metrics.className = 'metric';
  const usage = run.usage;
  const tokens = usage?.input_tokens == null ? '—' : usage.input_tokens + (usage.output_tokens || 0);
  const elapsed = document.createElement('span');
  elapsed.dataset.started = run.started;
  elapsed.textContent = (run.seconds ?? (run.done ? '—' : Math.round(Date.now()/1000 - run.started))) + 's';
  metrics.append('用时 ', elapsed,
    ' · 首次动作 ' + (run.first_event_seconds ?? '—') + 's · 模型请求 ' + (usage?.requests ?? '—'),
    ' · 已回传 Token ' + tokens, run.status === 'cancelled' ? '（中断，可能不完整）' : '',
    run.stop_seconds != null ? ' · 停止 ' + run.stop_seconds + 's' : '',
    !run.done ? '' : run.diff_error || run.changed_count == null
      ? ' · 文件改动数未知' : ' · 改动 ' + run.changed_count + ' 个文件');
  showCheckpoints(el, run);
  if (run.code_version) {
    const version = paragraph(el, '沙箱 Git 版本：' + run.code_version.slice(0, 12));
    version.className = 'muted';
    const git = latest.git_sync;
    if (git?.remote_saved && git.repo && git.remote_head === run.code_version) {
      const link = document.createElement('a');
      link.href = 'https://github.com/' + git.repo + '/commit/' + run.code_version;
      link.target = '_blank';
      link.rel = 'noreferrer';
      link.textContent = ' 查看提交';
      version.append(link);
    }
  }
  const saveStatus = {saved:'已保存最终版本',
    failed:'最终版本保存失败，请检查工作区。',
    unconfirmed:run.save_error ? '最终版本保存状态尚未确认，请核对后再导出。' : '本轮没有可确认的源码版本。'};
  if (saveStatus[run.final_save_status]) paragraph(el, saveStatus[run.final_save_status]);
  else if (run.save_error) paragraph(el, '源码版本保存未完成；请先恢复工作区再导出。');
  if (run.error) paragraph(el, '原因：' + (run.error_reason || run.error));
  if (run.diff_error || (run.done && run.changed_count == null)) {
    paragraph(el, '未能生成本轮差异，请核对源码和版本保存状态。');
  } else if (run.done) {
    const button = document.createElement('button');
    button.textContent = '查看改动';
    button.style.marginTop = '8px';
    button.onclick = async () => {
      try {
        const data = await request('/spike/changes/' + run.id);
        const pre = document.createElement('pre');
        pre.textContent = data.text || '本轮没有文件改动';
        button.replaceWith(pre);
      } catch (e) { toast(e.message); }
    };
    // Keep an expanded diff open across reconnects and Git status updates.
    const previous = $(el.id);
    const expanded = previous?.dataset.version === el.dataset.version && previous.querySelector('pre');
    el.append(expanded || button);
  }
  return el;
}
function updateHistory(full) {
  const history = $('runs');
  if (full) {
    history.replaceChildren(...latest.runs.slice().reverse().map(runRow));
  } else if (latest.active) {
    const previous = $('run-' + latest.active.id);
    const row = runRow(latest.active);
    if (previous) previous.replaceWith(row);
    else history.prepend(row);
  }
}

const delivery = {queued:'已收到，等待本步完成', delivered:'已送入模型，查看回复确认结果',
                  unknown:'送达情况未确认，请先核对回复和改动', not_delivered:'已留存，未送达本轮任务'};
function saving(run) {
  return run && !run.done && run.final_save_status === 'pending';
}
function updateStatus() {
  const {active, pending, workspace, runs} = latest;
  const run = active || runs.at(-1);
  $('status').textContent = saving(run) ? '正在保存最终版本' : run ? (labels[run.status] || run.status) :
    workspace.provider === 'e2b' && !workspace.ready ? '等待沙箱连接' : '准备就绪';
  const receipts = run?.steering || [];
  $('steering').hidden = !receipts.length;
  $('steering').replaceChildren(...receipts.map(item => {
    const row = document.createElement('div');
    row.textContent = (delivery[item.status] || item.status) + '：' + readablePrompt(item.text);
    return row;
  }));
  const questions = !active || active.done ? Object.values(pending).flatMap(call => call.questions) : [];
  const waiting = questions.length > 0;
  $('questions').textContent = !waiting ? '' : questions.length > 1 ?
    '请逐题选择，答完后点击「提交全部回答」。' : questions[0].multi_select ?
      '本题可以多选。选好后点击「确认选择」，也可以直接输入回答。' :
      '点击选项即可提交，也可以直接输入回答。';
  const running = active?.status === 'running' && !active.done && !saving(active);
  $('stop').disabled = workspace.busy || (!running && !waiting);
  $('chat').contentWindow.spikeSetTaskState?.(latest);
}

let lastCompletion, elapsedTimer;
function render(state, packet) {
  const previous = latest;
  latest = state;
  renderControls();
  updateStatus();
  const gitChanged = JSON.stringify(previous?.git_sync) !== JSON.stringify(state.git_sync);
  updateHistory(!!packet.runs || gitChanged);
  clearInterval(elapsedTimer);
  if (state.active && !state.active.done) {
    const elapsed = $('run-' + state.active.id).querySelector('[data-started]');
    elapsedTimer = setInterval(() => {
      elapsed.textContent = Math.round(Date.now()/1000 - elapsed.dataset.started) + 's';
    }, 1000);
  }
  const done = state.runs.findLast(row => row.done);
  const completion = done && done.id + '/' + done.status;
  const finished = completion !== lastCompletion;
  if (finished) {
    lastCompletion = completion;
    $('chat').contentWindow.spikeSync?.().then(applied => {
      // Let the next event or recovery snapshot retry this same completion.
      if (!applied && lastCompletion === completion) lastCompletion = undefined;
    });
    loadTranscript();
  }
  if (packet.files) {
    const changed = JSON.stringify(previous?.files) !== JSON.stringify(state.files);
    if (changed || finished || !packet.runs) updateFiles(changed);
  }
  if (!previous) openLinkedCode();
}

const refreshIfOffline = watchWorkbench(render, () => {
  $('status').textContent = '连接已断开；服务恢复后自动重连';
});
