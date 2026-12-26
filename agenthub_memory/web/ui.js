'use strict'
const $=id=>document.getElementById(id)
const token=location.hash.slice(1)
history.replaceState(null,'','/')
let state='shared',offset=0,request=0,timer,searchTimer,clients=[],spaces=[]
let category='all'
const names={codex:'Codex',dsh:'DSH',agy:'AGY',grok:'Grok',gemini:'Gemini',claude:'Claude'}
for(const dialog of document.querySelectorAll('dialog')){
  dialog.addEventListener('cancel',e=>{
    if(dialog.getAttribute('aria-busy')==='true')e.preventDefault()
  })
}
const date=ts=>new Date(ts*1000).toLocaleDateString('zh-CN')
function node(tag,value,cls){
  const el=document.createElement(tag)
  if(value!==undefined)el.textContent=value
  if(cls)el.className=cls
  return el
}
function notice(text){
  clearTimeout(timer)
  $('notice').textContent=text
  $('notice').hidden=false
  timer=setTimeout(()=>{$('notice').hidden=true},4000)
}
async function api(payload){
  const response=await fetch('/api',{method:'POST',cache:'no-store',credentials:'omit',
    headers:{'Content-Type':'application/json',Authorization:'Bearer '+token},
    body:JSON.stringify(payload)})
  if(!response.ok)throw new Error(response.status===403?'管理会话失效，请重新运行 panel。':'记录已变化、重复或包含敏感字段，请刷新后重试。')
  return response.json()
}
function confirmAction(item,op,title){
  const fixed={id:item.id,state:item.state,space:$('space').value,token:item.token,op}
  $('actionTitle').textContent=title
  $('target').textContent=$('space').selectedOptions[0].textContent+' · '+item.id.slice(0,10)
  $('body').value=item.text
  $('body').readOnly=op!=='revise'
  $('audience').hidden=!['approve','access'].includes(op)
  $('choices').replaceChildren()
  const allowed=clients.filter(c=>(item.ceiling??clients).includes(c)&&
    (op!=='approve'||!item.replacement||item.replacement.audience.includes(c)))
  for(const client of allowed){
    const box=node('input'),label=node('label')
    box.type='checkbox'
    box.checked=(item.audience??allowed).includes(client)
    box.value=client
    label.append(box,names[client]||client)
    $('choices').append(label)
  }
  $('duration').hidden=op!=='expiry'
  $('days').value=item.expires?Math.max(1,Math.ceil((item.expires*1000-Date.now())/86400000)):30
  $('versions').replaceChildren()
  $('versions').hidden=op!=='history'
  $('confirm').hidden=op==='history'
  $('cancel').textContent=op==='history'?'关闭':'取消'
  $('explain').textContent={
    remove:'撤回后本条和版本历史一起移除。已经发送的副本可能仍在对话中。',
    revise:item.state==='pending'?'编辑后仍需审核。':'编辑会沿用本机可见范围并取消云端授权。需要时请重新授权。',
    access:'仅勾选的本机端能查询。此操作不改变单独授予的 ChatGPT 权限。',
    approve:'请逐字核对内容。仅向勾选的本机端发布。重复项合并来源，保留原可见范围。',
    expiry:'更改有效期会撤销此条的云端授权。到期后无法检索。',
    history:'最多保留 20 个旧版。旧版仅供本机核对。',
    recheck:'仅在确认内容仍然准确时继续。这会记录复核日期，不改变可见端、云授权、有效期或检索顺序。冲突和临期提示仍保留。',
    'allow-cloud':'仅允许个人 ChatGPT 通过只读插件查询上方这条内容。已有聊天可能保留查询结果。',
    'deny-cloud':'停止后续云端读取，保留本机授权和已有聊天记录。'
  }[op]
  if(op==='approve'&&item.replacement){
    $('explain').textContent='批准后替换下方已发布记录，保留其历史，不继承云端授权。'
    $('versions').hidden=false
    $('versions').append(node('strong','将被替换'),node('p',item.replacement.text))
  }
  if(op==='history'){
    const entry=node('div','正在读取…')
    $('versions').append(entry)
    api(fixed).then(data=>{
      entry.replaceChildren()
      for(const v of data.versions)entry.append(node('code',date(v.changed)+' · '+v.id.slice(0,10)),node('p',v.text))
    }).catch(e=>{entry.textContent=e.message})
  }
  $('confirm').onclick=async()=>{
    $('modal').setAttribute('aria-busy','true')
    $('cancel').disabled=$('confirm').disabled=true
    try {
      if(op==='recheck')fixed.confirmed=true
      if(op==='revise')fixed.text=$('body').value
      if(op==='approve'||op==='access'){
        fixed.clients=[...$('choices').querySelectorAll('input:checked')].map(e=>e.value)
        if(!fixed.clients.length){$('explain').textContent='请至少选择一个本机可见端。';return}
      }
      if(op==='expiry'){
        if(!$('days').value||!$('days').reportValidity())return
        fixed.days=Number($('days').value)
      }
      await api(fixed)
      $('modal').close()
      notice(op==='recheck'?'已记录复核日期':'操作已完成')
      await load()
    }catch(e){$('explain').textContent=e.message+' 可先复制当前编辑内容。'}
    finally{$('modal').removeAttribute('aria-busy');$('cancel').disabled=$('confirm').disabled=false}
  }
  $('modal').showModal()
}
function actionButton(label,fn,cls){
  const button=node('button',label,cls)
  button.onclick=fn
  return button
}
function compare(item,other,undo=false){
  const space=$('space').value,dialog=$('decisionModal')
  const side=(label,value)=>{
    const block=node('section',undefined,'compare')
    block.append(node('strong',label),node('p',value||'原记录已不可用'))
    return block
  }
  $('decisionTitle').textContent=undo?'取消替换计划':'核对两条记忆'
  $('comparison').replaceChildren(side('当前发布',other.text),side('待审候选',item.text))
  $('decisionHint').textContent=undo?'已发布内容不变。候选将恢复为独立待审。':
    '保留原项会移除待审候选。登记替换后仍需另行批准，期间原项继续有效。'
  $('keep').hidden=undo
  $('replace').textContent=undo?'确认取消替换':'登记替换'
  const submit=async action=>{
    dialog.setAttribute('aria-busy','true')
    $('abstain').disabled=$('keep').disabled=$('replace').disabled=true
    try{
      await api({op:'resolve',space,id:item.id,token:item.token,current:other.id,current_token:other.token,action})
      dialog.close()
      notice({keep:'已保留原项',replace:'已登记替换，请核对后批准',cancel:'已取消替换计划'}[action])
      await load()
    }catch(e){$('decisionHint').textContent=e.message}
    finally{dialog.removeAttribute('aria-busy');$('abstain').disabled=$('keep').disabled=$('replace').disabled=false}
  }
  $('abstain').onclick=()=>dialog.close()
  $('keep').onclick=()=>submit('keep')
  $('replace').onclick=()=>submit(undo?'cancel':'replace')
  dialog.showModal()
}
function card(item){
  const el=node('article'),meta=node('div',undefined,'meta')
  const source=node('span',item.sources.map(x=>names[x]||x).join(' + ')+(item.previous?' · 已编辑':''))
  const code=node('code',item.id.slice(0,10))
  code.title=item.id
  meta.append(source,node('time',new Date(item.created*1000).toLocaleString('zh-CN')),code)
  el.append(meta,node('p',item.text))
  const tags=node('div',undefined,'tags')
  if(item.state==='shared'){
    const visible=(item.audience??clients).filter(c=>clients.includes(c)).map(x=>names[x])
    tags.append(node('span',visible.length?visible.join(' · '):'本机各端不可见'))
    if(item.cloud)tags.append(node('span','ChatGPT 已授权','cloud'))
  }else tags.append(node('span','待审核'))
  if(item.expires)tags.append(node('span',date(item.expires)+' 到期','warn'))
  el.append(tags)
  if(item.replacement){
    const banner=node('div',item.replacement.stale?'原记录已变化，须重新核对。':'已登记替换，原项仍在使用。','pending')
    banner.append(actionButton('取消替换',()=>compare(item,item.replacement,true)))
    el.append(banner)
  }else if(item.similar.length){
    const more=node('details')
    more.append(node('summary','有 '+item.similar.length+' 条内容需要核对'))
    item.similar.forEach(other=>{
      const peer=node('section')
      peer.append(node('strong',other.reason+' · '+(other.state==='pending'?'待审核':'已发布')),node('p',other.text))
      if(item.state==='pending'&&other.state==='shared')
        peer.append(actionButton('对比裁决',()=>compare(item,other)))
      more.append(peer)
    })
    el.append(more)
  }
  const actions=node('div',undefined,'actions')
  function action(label,op,cls){
    const b=node('button',label,cls)
    b.onclick=()=>confirmAction(item,op,label)
    actions.append(b)
  }
  action(item.state==='pending'?'拒绝':'撤回','remove','danger')
  if(item.versions)action('历史 '+item.versions,'history')
  if(!item.replacement)action('有效期','expiry')
  if(item.state==='shared'){
    action('可见端','access')
    if($('space').value==='global')action(item.cloud?'取消云端授权':'授权 ChatGPT',item.cloud?'deny-cloud':'allow-cloud')
    else if(item.lesson&&spaces.length>2) actions.append(actionButton('迁移经验',()=>lesson(item)))
  }
  if(!item.replacement)action('编辑','revise')
  if(item.state==='pending'&&!item.replacement?.stale)
    action(item.replacement?'批准替换':'批准发布','approve','primary')
  el.append(actions)
  return el
}
function lifecycleCard(item){
  const row=node('article',undefined,'reviewItem')
  const meta=node('div',undefined,'meta')
  const reason=item.reasons.map(k=>({due:item.stale?'可能过时':'长期未核',conflict:'同名异文',expiring:'即将到期'})[k]).join(' · ')
  meta.append(node('span',reason,item.stale?'aged':''),node('time',item.checked?'上次审核 '+date(item.checked):'创建于 '+date(item.created)),
    node('code',item.id.slice(0,10)))
  row.append(meta,node('p',item.text))
  const open=(view,text)=>{
    clearTimeout(searchTimer)
    state=view
    category='all'
    offset=0
    $('query').value=Array.from(text.split(/[\r\n]/)[0]).slice(0,70).join('')
    load()
  }
  if(item.peers.length){
    const other=node('details')
    other.append(node('summary','对照同名内容 · 最多展示 3 条'))
    for(const peer of item.peers){
      const section=node('section')
      section.append(node('p',peer.text),actionButton(peer.state==='pending'?'查看待审候选':'查看已发布项',()=>open(peer.state,peer.text)))
      other.append(section)
    }
    row.append(other)
  }
  const actions=node('div',undefined,'actions')
  const age=item.age?item.age+' 天未复核':item.checked?'24 小时内已审核':'新建不足一天'
  const until=item.expires?' · '+date(item.expires)+' 到期':''
  actions.append(node('small',age+until+(item.planned?' · 请先处理替换计划':''),item.stale?'aged':''),
    actionButton('查看原项',()=>open('shared',item.text)))
  if(item.can_recheck){
    const button=actionButton('仍然有效',()=>confirmAction(item,'recheck','确认仍然有效'))
    button.className='primary'
    actions.append(button)
  }
  row.append(actions)
  return row
}
const eventLabels={keep:'保留原项',replace:'登记替换',cancel:'取消替换','replace-approved':'批准替换',rechecked:'确认仍然有效',
  transfer:'迁入经验',approve:'批准发布',merge:'合并来源',remove:'撤回或拒绝',revise:'修订正文',
  access:'调整可见端',expiry:'修改有效期','allow-cloud':'授权 ChatGPT','deny-cloud':'撤销云端授权'}
function eventRow(item){
  const row=node('article'),meta=node('div',undefined,'meta')
  meta.append(node('span',eventLabels[item.action]||item.action),
    node('time',new Date(item.created*1000).toLocaleString('zh-CN')),
    node('code',[item.id,item.other].filter(Boolean).map(id=>id.slice(0,10)).join(' · ')))
  row.append(meta)
  return row
}
async function load(){
  const ticket=++request
  const space=$('space').value
  $('cards').replaceChildren()
  const lifecycle=state==='lifecycle'
  $('lesson').hidden=space==='global'||lifecycle
  $('filters').hidden=!lifecycle
  if(lifecycle)for(const button of $('filters').children){
    button.setAttribute('aria-pressed',String(button.dataset.category===category))
    button.querySelector('b').textContent='…'
  }
  $('tools').hidden=state==='events'
  $('crumb').textContent=$('space').selectedOptions[0]?.textContent||'记忆库'
  $('back').disabled=$('next').disabled=true
  $('heading').textContent={shared:'已发布',pending:'待审核',expiring:'即将到期',events:'变更记录',lifecycle:'定期复核'}[state]
  $('hint').textContent=state==='expiring'?'未来 7 天到期的记忆，可在这里调整有效期。':state==='pending'?'核对来源和范围后再发布。待审内容不会出现在检索结果中。':
   space==='global'?'按条设置本机可见范围。ChatGPT 需要另行授权。':'仅在当前项目授权的客户端中检索。'
  if(state==='events')$('hint').textContent='仅显示当前范围从 1.0 起记录的操作和条目标识，不含记忆正文。'
  if(lifecycle)$('hint').textContent='已发布内容满 90 天未复核会在此提醒，满 180 天提示可能过时。另列同名异文和 7 天内到期的记录，原因可重叠。'
  document.querySelectorAll('nav button').forEach(b=>{
    b.classList.toggle('selected',b.dataset.state===state)
    b.setAttribute('aria-pressed',String(b.dataset.state===state))
  })
  try{
    const journal=state==='events'
    const data=await api(journal?{op:'events',space,offset}:{op:'list',space,state,offset,query:$('query').value,category})
    if(ticket!==request)return
    if(offset&&!data.items.length){offset=Math.max(0,offset-20);return load()}
    $('np').textContent=data.counts.pending||0
    $('ns').textContent=data.counts.shared||0
    $('ne').textContent=data.counts.expiring||0
    if(!journal)clients=data.clients
    if(lifecycle)for(const button of $('filters').children)button.querySelector('b').textContent=data.totals[button.dataset.category]
    const status={online:'在线',unknown:'未连接',stale:'状态已过期',auth:'鉴权失败',connecting:'正在连接',starting:'正在启动',retrying:'正在重试'}
    $('service').textContent='ChatGPT 隧道 · '+(status[data.tunnel]||'请检查连接')
    $('service').className=data.tunnel==='online'?'live':''
    $('cards').replaceChildren(...data.items.map(journal?eventRow:lifecycle?lifecycleCard:card))
    if(!data.items.length)$('cards').append(node('article',journal?'还没有变更记录':$('query').value?'没有匹配的记忆':lifecycle?'当前筛选下没有需要复核的记忆':state==='expiring'?'未来 7 天没有到期的记忆':state==='pending'?'没有待审条目':'还没有发布记忆','empty'))
    $('page').textContent='第 '+(1+offset/20)+' 页'
    $('back').disabled=!offset
    $('next').disabled=!data.more
  }catch(e){if(ticket===request){$('cards').replaceChildren(node('article',e.message,'empty'));$('page').textContent='加载失败'}}
}
function reset(){clearTimeout(searchTimer);offset=0;category='all';$('query').value='';load()}
for(const button of $('filters').children)button.onclick=()=>{
  clearTimeout(searchTimer)
  category=button.dataset.category
  offset=0
  load()
}
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>{state=b.dataset.state;reset()})
$('space').onchange=reset
$('refresh').onclick=load
$('closeInventory').onclick=()=>$('inventory').close()
$('vaults').onclick=async()=>{
  const body=$('inventoryBody')
  body.replaceChildren(node('p','读取目录中…'))
  $('inventory').showModal()
  try{
    const items=await api({op:'vault_inventory'})
    body.replaceChildren()
    if(!items.length)body.append(node('p','还没有项目私库。在目标项目根目录运行 vault init 即可建立。'))
    for(const [client,name] of Object.entries(names)){
      const entries=items.filter(v=>v.environment===client)
      if(!entries.length)continue
      const block=node('section')
      block.append(node('h3',name+' · '+entries.length+' 个项目'))
      for(const row of entries.sort((a,b)=>a.project.localeCompare(b.project,'zh-CN'))){
        const line=node('div')
        line.append(node('strong',row.project),node('code',row.id),node('span',row.count+' 条'))
        block.append(line)
      }
      body.append(block)
    }
  }catch(e){body.replaceChildren(node('p',e.message))}
}
$('cancel').onclick=()=>$('modal').close()
$('discard').onclick=()=>$('lessonModal').close()
$('lesson').onclick=()=>lesson()
function lesson(item=null){
  const space=$('space').value
  const project=$('space').selectedOptions[0].textContent
  const form=['topic','context','decision','evidence'].map($)
  let preview=null
  const target=$('targetSpace')
  target.replaceChildren(new Option('请选择已登记的项目',''))
  for(const s of spaces)if(s.id!==space&&s.id!=='global')target.add(new Option(s.label,s.id))
  $('targetLabel').hidden=!item
  $('lessonTitle').textContent=item?'迁移项目经验':'记录项目经验'
  $('projectName').textContent=project+(item?' · '+item.id.slice(0,10):'')
  $('lessonHint').textContent=item?'请改写成可复用的经验，去除原项目名称、个人信息和路径。仅迁入目标项目待审区，不同步后续修订。':
    '仅提交到当前项目的待审核列表。请勿填写密钥、私聊原文或未脱敏个人资料。'
  function invalidate(){
    preview=null
    $('lessonFields').hidden=false
    $('backEdit').hidden=true
    $('preview').replaceChildren()
    $('preview').hidden=true
    $('lessonError').textContent=''
    $('submitLesson').textContent=item?'预览迁移':'提交审核'
  }
  for(const field of form){field.value='';field.oninput=invalidate}
  target.onchange=invalidate
  $('backEdit').onclick=()=>{invalidate();$('topic').focus()}
  invalidate()
  $('submitLesson').onclick=async()=>{
    if(item&&!target.value){$('lessonError').textContent='请选择目标项目';return}
    if(form.some(i=>!i.value.trim())){$('lessonError').textContent='请填完四项内容再继续';return}
    $('lessonModal').setAttribute('aria-busy','true')
    $('backEdit').disabled=$('submitLesson').disabled=true
    for(const field of [...form,target,$('discard')])field.disabled=true
    try{
      const fields={title:$('topic').value,context:$('context').value,decision:$('decision').value,evidence:$('evidence').value}
      const payload=item?{op:preview?'transfer':'preview',space,id:item.id,token:item.token,target:target.value,fields,preview}:
        {op:'lesson',space,fields}
      const result=await api(payload)
      if(payload.op==='preview'){
        preview=result.preview
        $('lessonFields').hidden=true
        $('backEdit').hidden=false
        $('preview').hidden=false
        $('preview').replaceChildren(node('strong','迁入 '+target.selectedOptions[0].textContent),node('p',result.text),
          node('small','可见上限 · '+result.ceiling.map(c=>names[c]||c).join('、')+
            (result.expires?' · '+date(result.expires)+' 到期':'')))
        $('submitLesson').textContent='确认迁入待审区'
        $('lessonModal').scrollTop=0
        $('lessonError').textContent=''
        return
      }
      $('lessonModal').close()
      if(item)$('space').value=target.value
      notice(item?'已迁入目标项目，请单独审核':result.new?'已提交审核':'已合并重复来源')
      state='pending'
      reset()
    }catch(e){invalidate();$('lessonError').textContent=e.message}
    finally{
      $('lessonModal').removeAttribute('aria-busy')
      for(const field of [...form,target,$('discard'),$('submitLesson'),$('backEdit')])field.disabled=false
    }
  }
  $('lessonModal').showModal()
}
$('back').onclick=()=>{offset-=20;load()}
$('next').onclick=()=>{offset+=20;load()}
$('query').oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>{offset=0;load()},180)}
api({op:'spaces'}).then(items=>{
  spaces=items
  items.forEach(v=>$('space').add(new Option(v.label,v.id)))
  load()
}).catch(e=>{$('cards').append(node('article',e.message,'empty'))})
