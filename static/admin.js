const $=s=>document.querySelector(s);
async function adminApi(url,options={}){const response=await fetch(url,{credentials:"same-origin",...options});const data=await response.json().catch(()=>({}));if(!response.ok)throw new Error(data.message||"Request failed ("+response.status+")");return data}
function safe(value){return String(value??"").replace(/[&<>"']/g,ch=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[ch]))}
function table(headers,rows){if(!rows.length)return '<p class="admin-empty">No records yet.</p>';return '<table class="admin-table"><thead><tr>'+headers.map(h=>'<th>'+h+'</th>').join("")+'</tr></thead><tbody>'+rows.join("")+'</tbody></table>'}
function renderStats(counts){const labels={users:"Registered students",skills:"Available skills",exchanges:"Peer exchanges",videos:"Uploaded videos",certificates:"Certificates",lesson_completions:"Completed basic courses"};$("#adminStats").innerHTML=Object.entries(labels).map(([key,label])=>'<div class="admin-stat"><span>'+label+'</span><strong>'+Number(counts[key]||0).toLocaleString()+'</strong></div>').join("")}
async function loadOverview(){const data=await adminApi("/api/admin/overview");renderStats(data.counts);$("#adminUsers").innerHTML=table(["Name","Email","Joined"],data.recent_users.map(u=>'<tr><td>'+safe(u.name)+'</td><td>'+safe(u.email)+'</td><td>'+safe(u.created_at)+'</td></tr>'));$("#adminExchanges").innerHTML=table(["Students","Status","Created"],data.recent_exchanges.map(e=>'<tr><td>'+safe(e.requester_name)+' ↔ '+safe(e.peer_name)+'</td><td><span class="admin-status">'+safe(e.status)+'</span></td><td>'+safe(e.created_at)+'</td></tr>'));$("#adminVideos").innerHTML=table(["Video","Skill","Uploaded by","Exchange"],data.recent_videos.map(v=>'<tr><td>'+safe(v.title)+'<br><small>'+safe(v.original_name)+'</small></td><td>'+safe(v.skill)+'</td><td>'+safe(v.uploader_name)+'</td><td>#'+safe(v.exchange_id)+'</td></tr>'))}
async function runHealth(){const button=$("#runHealth");button.disabled=true;button.textContent="Checking…";try{const data=await adminApi("/api/admin/health");const failed=data.checks.some(c=>c.status!=="pass");$("#healthSummary").textContent=failed?"Issues found":"All checks passed";$("#healthSummary").className="admin-status "+(failed?"fail":"pass");$("#healthChecks").innerHTML=data.checks.map(c=>'<div class="admin-check"><strong>'+safe(c.name)+' <span class="admin-status '+safe(c.status)+'">'+safe(c.status)+'</span></strong><p>'+safe(c.detail)+'</p></div>').join("")}catch(error){$("#healthSummary").textContent="Check failed";$("#healthSummary").className="admin-status fail";$("#healthChecks").innerHTML='<p class="admin-empty">'+safe(error.message)+'</p>'}finally{button.disabled=false;button.textContent="Run system checks"}}
async function refresh(){try{await loadOverview()}catch(error){document.querySelector("main").innerHTML='<section class="admin-panel"><h1>Could not load admin dashboard</h1><p>'+safe(error.message)+'</p><p>Check that your account email is listed in the Vercel ADMIN_EMAILS environment variable.</p><a href="/">Return to LearnLoop</a></section>'}}
$("#refreshAdmin").addEventListener("click",refresh);$("#runHealth").addEventListener("click",runHealth);$("#adminLogout").addEventListener("click",async()=>{try{await adminApi("/api/logout",{method:"POST"});location.href="/"}catch(error){alert(error.message)}});refresh();

const testForm=$("#adminTestVideoForm");
if(testForm){
  const testStatus=$("#adminTestVideoStatus");
  const testPreview=$("#adminTestVideoPreview");
  const testPlayer=$("#adminTestVideoPlayer");
  const testSubmit=$("#adminTestVideoSubmit");
  async function showTestPreview(data){
    testPlayer.pause();testPlayer.removeAttribute("src");testPlayer.load();
    testPlayer.src=data.preview_url;$("#adminTestVideoPreviewTitle").textContent=data.title;
    const chapterBox=$("#adminTestVideoChapterButtons");
    chapterBox.innerHTML=data.chapters.map(chapter=>'<div class="admin-check"><button type="button" class="btn outline admin-test-chapter" data-seconds="'+Number(chapter.seconds)+'">'+safe(chapter.timestamp)+' · '+safe(chapter.title)+'</button></div>').join("");
    chapterBox.querySelectorAll(".admin-test-chapter").forEach(button=>button.addEventListener("click",()=>{
      const seek=()=>{testPlayer.currentTime=Number(button.dataset.seconds);const playPromise=testPlayer.play();if(playPromise&&typeof playPromise.catch==="function")playPromise.catch(()=>{});};
      if(testPlayer.readyState>=1)seek();else testPlayer.addEventListener("loadedmetadata",seek,{once:true});
    }));
    testPreview.hidden=false;
    testStatus.textContent="Test video ready. File: "+data.filename;
  }
  testForm.addEventListener("submit",async event=>{
    event.preventDefault();
    const file=$("#adminTestVideoFile").files[0];
    if(!file){testStatus.textContent="Choose a video file first.";return}
    if(file.size>50*1024*1024){testStatus.textContent="The video must be 50 MB or smaller. Compress it before uploading.";return}
    testSubmit.disabled=true;testSubmit.textContent="Preparing upload…";testStatus.textContent="Preparing secure upload to Supabase Storage…";
    try{
      const formData=new FormData(testForm);
      const prepared=await adminApi("/api/admin/test-video/upload-url",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({title:formData.get("title"),filename:file.name,file_size:file.size,content_type:file.type,chapters:formData.get("chapters")})});
      testSubmit.textContent="Uploading to storage…";
      const uploaded=await fetch(prepared.upload_url,{method:"PUT",headers:{"Content-Type":prepared.content_type},body:file});
      if(!uploaded.ok){const detail=await uploaded.text();throw new Error("Supabase upload failed ("+uploaded.status+"). "+detail.slice(0,180))}
      testSubmit.textContent="Saving test details…";
      const saved=await adminApi("/api/admin/test-video/complete-upload",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({storage_path:prepared.storage_path,title:prepared.title,filename:prepared.filename,chapters:prepared.chapters})});
      await showTestPreview(saved);
      testStatus.textContent=saved.message+" File: "+saved.filename;
    }catch(error){testStatus.textContent=error.message}
    finally{testSubmit.disabled=false;testSubmit.textContent="Upload test video"}
  });
  adminApi("/api/admin/test-video/preview").then(showTestPreview).catch(()=>{});
  $("#adminTestVideoClear").addEventListener("click",async()=>{
    try{const data=await adminApi("/api/admin/test-video/clear",{method:"POST"});testPlayer.pause();testPlayer.removeAttribute("src");testPlayer.load();testPreview.hidden=true;testStatus.textContent=data.message;testForm.reset()}
    catch(error){testStatus.textContent=error.message}
  });
}
