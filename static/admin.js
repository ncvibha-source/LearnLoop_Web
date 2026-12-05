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
  testForm.addEventListener("submit",async event=>{
    event.preventDefault();
    const file=$("#adminTestVideoFile").files[0];
    if(!file){testStatus.textContent="Choose a video file first.";return}
    if(file.size>100*1024*1024){testStatus.textContent="The video must be 100 MB or smaller.";return}
    testSubmit.disabled=true;testSubmit.textContent="Uploading…";testStatus.textContent="Uploading and validating your test video…";
    try{
      const formData=new FormData(testForm);
      const data=await adminApi("/api/admin/test-video",{method:"POST",body:formData});
      testPlayer.pause();testPlayer.removeAttribute("src");testPlayer.load();
      testPlayer.src=data.preview_url;$("#adminTestVideoPreviewTitle").textContent=data.title;
      const chapterBox=$("#adminTestVideoChapterButtons");
      chapterBox.innerHTML=data.chapters.map((chapter,index)=>'<div class="admin-check"><button type="button" class="btn outline admin-test-chapter" data-seconds="'+Number(chapter.seconds)+'">'+safe(chapter.timestamp)+' · '+safe(chapter.title)+'</button></div>').join("");
      chapterBox.querySelectorAll(".admin-test-chapter").forEach(button=>button.addEventListener("click",()=>{
        testPlayer.currentTime=Number(button.dataset.seconds);
        const playPromise=testPlayer.play();if(playPromise&&typeof playPromise.catch==="function")playPromise.catch(()=>{});
      }));
      testPreview.hidden=false;testStatus.textContent=data.message+" File: "+data.filename;
    }catch(error){testStatus.textContent=error.message}
    finally{testSubmit.disabled=false;testSubmit.textContent="Upload test video"}
  });
  $("#adminTestVideoClear").addEventListener("click",async()=>{
    try{const data=await adminApi("/api/admin/test-video/clear",{method:"POST"});testPlayer.pause();testPlayer.removeAttribute("src");testPlayer.load();testPreview.hidden=true;testStatus.textContent=data.message;testForm.reset()}
    catch(error){testStatus.textContent=error.message}
  });
}
