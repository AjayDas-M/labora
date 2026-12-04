/* ---- Bulk import (students & faculty): CSV / Excel only. Preview + validation first; nothing is added until Confirm Import. ---- */
var CD='https://cdnjs.cloudflare.com/ajax/libs/',LD={};
function load(u){return LD[u]||(LD[u]=new Promise(function(r,j){var s=document.createElement('script');s.src=u;s.onload=r;s.onerror=function(){delete LD[u];j(new Error('Could not load the spreadsheet reader. Check your internet connection and try again.'))};document.head.appendChild(s)}))}
function readSheet(file){var n=file.name.toLowerCase(),csv=/\.csv$/.test(n);
 if(!/\.(csv|xlsx|xls)$/.test(n))return Promise.reject(new Error('Unsupported file format. Please upload a .csv, .xlsx or .xls file.'));
 return load(CD+'xlsx/0.18.5/xlsx.full.min.js').then(function(){return csv?file.text():file.arrayBuffer()}).then(function(b){var w=XLSX.read(b,{type:csv?'string':'array'}),ws=w.Sheets[w.SheetNames[0]];return ws?XLSX.utils.sheet_to_json(ws,{header:1,defval:'',blankrows:false}):[]})}
var HD={name:/name/i,reg:/roll|reg/i,email:/mail/i,batch:/batch|programme|program|class/i,role:/design|role|position|title/i},
 FL={stu:{f:['name','reg','email','batch'],req:['name','reg'],lab:{name:'Student name',reg:'Roll number',email:'Email',batch:'Academic batch'}},
     fac:{f:['name','email','role'],req:['name','email','role'],lab:{name:'Faculty name',email:'Email',role:'Designation'}}};
function nrm(s){return String(s).toLowerCase().replace(/[\s·\-–—_]/g,'')}
function buildRows(kind,data,def){var C=FL[kind],hdr=data.length&&data[0].some(function(c){return/name/i.test(c)}),cols={};
 C.f.forEach(function(f,i){cols[f]=hdr?data[0].findIndex(function(c){return HD[f].test(String(c))}):i});
 var lost=hdr?C.req.filter(function(f){return cols[f]<0}).map(function(f){return C.lab[f]}):[];
 if(lost.length)return{err:'Column not found: '+lost.join(', ')+'. Check the header row.'};
 var seen={},rows=[];
 data.slice(hdr?1:0).forEach(function(r){var o={};C.f.forEach(function(f){o[f]=cols[f]>=0&&r[cols[f]]!=null?String(r[cols[f]]).trim():''});
  if(!C.f.some(function(f){return o[f]}))return;
  var miss=C.req.filter(function(f){return!o[f]}).map(function(f){return C.lab[f].toLowerCase()}),key=(kind==='stu'?o.reg:o.email).toLowerCase(),st='ok',msg='Ready';
  if(kind==='stu'){var b=o.batch?DB.batch.filter(function(x){return nrm(bLabel(x))===nrm(o.batch)})[0]:by(DB.batch,def);o.bid=b?b.id:'';o.bl=b?bLabel(b):o.batch}
  if(miss.length){st='miss';msg='Missing '+miss.join(', ')}
  else if(o.email&&!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(o.email)){st='miss';msg='Invalid email'}
  else if(kind==='stu'&&!o.bid){st='miss';msg=o.batch?'Unknown batch':'No batch selected'}
  else if((kind==='stu'?DB.stu:DB.fac).some(function(x){return(kind==='stu'?x.reg:x.email).toLowerCase()===key})){st='dup';msg='Already exists'}
  if(st==='ok'){if(seen[key]){st='dup';msg='Duplicate in file'}else seen[key]=1}
  o.st=st;o.msg=msg;rows.push(o)});
 return{rows:rows}}
function impPrev(){var I=S.imp,rs=I.rows,stu=I.kind==='stu',n=function(k){return rs.filter(function(x){return x.st===k}).length},v=function(x){return x?esc(x):'<span class="none">—</span>'};
 return'<div class="sum"><b>'+rs.length+' record'+(rs.length===1?'':'s')+' in '+esc(I.file)+'</b><span class="st ok">'+n('ok')+' ready</span><span class="st warn">'+n('miss')+' missing / invalid</span><span class="st na">'+n('dup')+' duplicate</span></div>'+
 '<div class="tw pv"><table><thead><tr><th>#</th>'+(stu?'<th>Student name</th><th>Roll number</th><th>Email</th><th>Academic batch</th>':'<th>Faculty name</th><th>Email</th><th>Designation</th>')+'<th>Status</th></tr></thead><tbody>'+
 rs.map(function(o,i){return'<tr><td data-l="#">'+(i+1)+'</td>'+(stu?'<td data-l="Student name">'+v(o.name)+'</td><td data-l="Roll number">'+v(o.reg)+'</td><td data-l="Email">'+v(o.email)+'</td><td data-l="Academic batch">'+v(o.bl)+'</td>':'<td data-l="Faculty name">'+v(o.name)+'</td><td data-l="Email">'+v(o.email)+'</td><td data-l="Designation">'+v(o.role)+'</td>')+'<td data-l="Status"><span class="st '+{ok:'ok',miss:'warn',dup:'na'}[o.st]+'">'+esc(o.msg)+'</span></td></tr>'}).join('')+'</tbody></table></div>'}
function impBuild(){var I=S.imp,box=document.getElementById('imp'),b=document.getElementById('impb'),er=document.getElementById('err'),sl=document.querySelector('.mb select[name=batch]'),r=buildRows(I.kind,I.data,sl?sl.value:'');
 er.textContent='';b.disabled=true;b.textContent='Confirm Import';I.rows=[];
 if(r.err){box.innerHTML='';er.textContent=r.err;return}
 if(!r.rows.length){box.innerHTML='';er.textContent='No records were found in this file.';return}
 I.rows=r.rows;box.innerHTML=impPrev();var ok=r.rows.filter(function(x){return x.st==='ok'}).length;b.disabled=!ok;b.textContent='Confirm Import'+(ok?' ('+ok+')':'')}
function impModal(){var m=S.modal,stu=m.t==='imp',N=stu?'students':'faculty',D=S.impDone,body;
 if(D)body='<div class="okbox" role="status"><span class="okc">'+ic('check')+'</span><div><b>'+D.n+' '+(D.n===1?N.replace(/s$/,''):N)+' imported successfully</b><p>'+(D.skip?D.skip+' record'+(D.skip===1?' was':'s were')+' skipped (missing, invalid or duplicate).':'No records were skipped.')+'</p><p class="none">Prototype: records were added to this session only. They are not saved to a database and will be lost on refresh.</p></div></div><div class="row"><button type="button" class="btn" data-a="mclose">Done</button></div>';
 else body=(stu?'<div class="fr">'+F('batch','Default academic batch (used when the file has no batch value)',DB.batch[0]&&DB.batch[0].id,DB.batch.map(function(b){return[b.id,bLabel(b)]}))+'</div>':'')+
  '<div><span class="lab">File (.csv, .xlsx or .xls)</span><label class="upl"><input type="file" class="sr" data-imp="'+m.t+'" accept=".csv,.xlsx,.xls"><span class="btn sec">'+ic('upload')+'Choose file</span><span id="fn" class="none">No file chosen</span></label></div>'+
  '<p class="none" style="font-size:13px;margin:0">'+(stu?'Columns: Student Name, Roll Number, Email (optional), Academic Batch (optional, e.g. MCA · 2025–2027). Duplicate roll numbers are skipped.':'Columns: Faculty Name, Email, Designation. Duplicate emails are skipped.')+'</p><div id="imp"></div><p id="err" class="err" role="alert"></p><div class="row"><button type="button" class="btn sec" data-a="mclose">Cancel</button><button class="btn" id="impb" disabled>Confirm Import</button></div>';
 return'<div class="mdl" data-a="mclose"><form class="mb wide" role="dialog" aria-modal="true" aria-label="Import '+N+'"><div class="ovh"><h2>Import '+N+'</h2><button type="button" class="x" data-a="mclose" aria-label="Close">'+ic('x')+'</button></div>'+body+'</form></div>'}
