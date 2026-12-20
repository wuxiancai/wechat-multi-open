const avatars = [
  ["basic/hand-drawn.png","手绘插画"],["basic/cyberpunk.png","赛博朋克"],["basic/color-gradient.png","炫彩渐变"],
  ["ip-collaboration/demon-slayer.png","鬼灭之刃"],["ip-collaboration/jujutsu-kaisen.png","咒术回战"],
  ["ip-collaboration/attack-on-titan.png","进击的巨人"],["ip-collaboration/bleach.png","死神"],
  ["ip-collaboration/one-piece-gear-five.png","海贼王"],["ip-collaboration/solo-leveling.png","我独自升级"]
];
let count=1, status=null;
const selections=[{name:"微信2",avatar:avatars[0][0],edited:false},{name:"微信3",avatar:avatars[1][0],edited:false}];
const $=id=>document.getElementById(id);
function renderInstances(){
  const root=$("instances");root.innerHTML="";
  for(let i=0;i<count;i++){
    const data=selections[i];
    const card=document.createElement("section");card.className="instance-card";
    card.innerHTML=`<div class="instance-head"><strong>新实例 ${i+1}</strong><small>独立微信副本</small></div><label class="field-label" for="name-${i}">微信显示名称</label><input class="name-input" id="name-${i}" maxlength="40" value="${escapeHtml(data.name)}" placeholder="例如：微信工作"><div class="avatar-label"><span>选择头像</span><em>共 9 款默认头像</em></div><div class="avatar-grid" id="avatars-${i}"></div>`;
    root.appendChild(card);
    card.querySelector(`#name-${i}`).addEventListener("input",e=>{selections[i].name=e.target.value;selections[i].edited=true;updateSummary()});
    const grid=card.querySelector(`#avatars-${i}`);
    avatars.forEach(([file,label])=>{
      const b=document.createElement("button");b.type="button";b.className="avatar"+(data.avatar===file?" selected":"");b.title=label;b.setAttribute("aria-label",label);
      const img=document.createElement("img");img.src="/assets/icons/"+file;img.alt=label;b.appendChild(img);
      b.addEventListener("click",()=>{selections[i].avatar=file;grid.querySelectorAll(".avatar").forEach(x=>x.classList.remove("selected"));b.classList.add("selected")});grid.appendChild(b);
    });
  }
  updateSummary();
}
function escapeHtml(s){return String(s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]))}
function updateSummary(){$("selection-summary").textContent=`准备创建 ${count} 个额外实例`;$("install").disabled=!(status?.ready);}
function renderUninstallList(){
  const root=$("uninstall-list");root.innerHTML="";
  const instances=(status?.instances||[]).filter(x=>x.managed);
  if(!instances.length){root.innerHTML='<p class="empty-list">暂无由本工具安装的微信实例。</p>';return;}
  instances.forEach(item=>{
    const row=document.createElement("div");row.className="uninstall-item";
    const info=document.createElement("div");info.className="uninstall-info";
    const name=document.createElement("strong");name.textContent=item.name||"微信实例";
    const detail=document.createElement("small");detail.textContent=item.bundle_id||item.path;
    info.append(name,detail);
    const button=document.createElement("button");button.className="danger-button";button.type="button";button.textContent="卸载";
    button.addEventListener("click",()=>uninstall(item,button));
    row.append(info,button);root.appendChild(row);
  });
}
async function uninstall(item,button){
  const isMac=status?.platform_key==="macos";
  const detail=isMac?"只删除微信副本应用，保留该实例的账号数据目录。":"只删除本工具创建的桌面快捷方式，不删除微信程序或账号数据。";
  if(!confirm(`确定卸载“${item.name}”吗？\n\n${detail}`))return;
  button.disabled=true;button.textContent="正在卸载…";
  try{
    const r=await fetch('/api/uninstall',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({path:item.path})});
    const data=await r.json();if(!r.ok||!data.ok)throw new Error(data.error||"卸载失败");
    const result=$("result");result.className="result success";result.textContent=data.message;
    await refresh();
  }catch(e){button.disabled=false;button.textContent="卸载";const result=$("result");result.className="result error";result.textContent="卸载失败："+e.message;}
}
async function refresh(){
  try{const r=await fetch('/api/status');status=await r.json();
    if(status.platform_key==="macos"&&Array.isArray(status.next_numbers)){
      status.next_numbers.forEach((n,i)=>{if(!selections[i].edited)selections[i].name=`微信${n}`;});
      renderInstances();
    }
    $("system").textContent=status.platform+" · 自动识别";
    $("status-title").textContent=status.ready?"已检测到微信，可以创建副本":"未检测到可用的微信安装";
    const existing=status.instances?.length||0;
    $("status-message").textContent=status.message+(status.platform_key==="macos"?` 已发现 ${existing} 个已有副本；新副本会自动使用未占用编号。`:"")+(status.source?" 路径："+status.source:"");
    $("status-icon").textContent=status.ready?"✓":"!";
    const notes=$("platform-notes");
    if(status.platform_key==="macos") notes.innerHTML="<li>新副本将安装到当前用户的“应用程序”目录，不覆盖原版或已有副本。</li><li>macOS 方案需要 ad-hoc 重签名，会移除原版签名中的部分权限；副本并非原版签名状态。</li><li>卸载只删除本工具创建的副本应用，微信账号数据目录会保留。</li><li>每个副本首次启动后，请分别使用不同微信账号登录。</li>";
    else if(status.platform_key==="windows") notes.innerHTML="<li>Windows 多开采用独立的进程启动机制，不复制原版微信程序。</li><li>所选名称和头像会用于桌面快捷方式；微信窗口内部标题仍由微信决定。</li><li>卸载只移除本工具创建的桌面快捷方式，不会删除微信程序或账号数据。</li><li>Windows 多账号数据隔离和不同版本兼容性仍需在 Windows 真机验证后才能确认。</li>";
    else notes.innerHTML="<li>当前系统不受支持。</li>";
    renderUninstallList();updateSummary();
  }catch(e){$("status-title").textContent="无法连接本地安装服务";$("status-message").textContent=String(e);}
}
document.querySelectorAll("[data-count]").forEach(b=>b.addEventListener("click",()=>{count=Number(b.dataset.count);document.querySelectorAll("[data-count]").forEach(x=>x.classList.toggle("selected",x===b));renderInstances()}));
$("refresh").addEventListener("click",refresh);
$("install").addEventListener("click",async()=>{
  const items=selections.slice(0,count).map(x=>({...x}));
  if(items.some(x=>!x.name.trim())){alert("请填写每个微信实例的显示名称。");return;}
  if(new Set(items.map(x=>x.name.trim())).size!==items.length){alert("两个实例的显示名称不能相同。");return;}
  const button=$("install");button.disabled=true;button.textContent="正在安装…";
  const result=$("result");result.className="result";result.textContent="正在复制微信、设置名称和头像并验证签名，请稍候。";
  try{const r=await fetch('/api/install',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({items})});const data=await r.json();
    if(!r.ok||!data.ok)throw new Error(data.error||"安装失败");
    result.className="result success";result.textContent=data.message+"\n\n"+data.created.map(x=>`${x.name}\n${x.bundle_id}\n${x.path}`).join("\n\n");
    await refresh();
  }catch(e){result.className="result error";result.textContent="安装未完成："+e.message;}
  finally{button.textContent="一键安装";button.disabled=!(status?.ready);}
});
renderInstances();refresh();
