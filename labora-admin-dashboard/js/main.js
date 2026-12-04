/* ---- Handlers ---- */
IC.clock='<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>';IC.plus='<path d="M12 5v14M5 12h14"/>';IC.upload='<path d="M12 16V4M7 9l5-5 5 5"/><path d="M4 20h16"/>';IC.check='<path d="M5 12.5l4.5 4.5L19 7.5"/>';
var lastFocus=null;
function closeD(){S.detail=null;render();if(lastFocus&&document.body.contains(lastFocus))lastFocus.focus()}
document.addEventListener('click',function(e){var el=e.target.closest('[data-a]');if(!el)return;var a=el.dataset.a;
 if(a==='mclose'&&e.target!==el&&el.classList.contains('mdl'))return;
 if(a==='nav'){goPage(el.dataset.p);return}
 if(a==='go'){goPage(el.dataset.p,el.dataset.v);return}
 if(a==='pv'){S.pv=el.dataset.v;resetF();S.anim=true;render();return}
 if(a==='sv'){S.sv=el.dataset.v;resetF();S.anim=true;render();return}
 if(a==='pg'){var n=parseInt(el.dataset.n,10);if(n>0){S.pg=n;resUpdate()}return}
 if(a==='clear'){resetF();render();return}
 if(a==='view'){lastFocus=el;S.detail={t:el.dataset.t,id:el.dataset.id};render();var c=document.querySelector('.dr .x');if(c)c.focus();return}
 if(a==='close'){closeD();return}
 if(a==='new'||a==='edit'){S.modal={t:el.dataset.t,id:a==='edit'?el.dataset.id:null};S.imp=null;S.impDone=null;render();var i=document.querySelector('.mb input,.mb select');if(i)i.focus();return}
 if(a==='mclose'){S.modal=null;S.imp=null;S.impDone=null;render();return}
 if(a==='tog'){var o=by(el.dataset.t==='stu'?DB.stu:DB.fac,el.dataset.id);o.on=o.on?0:1;logAdd((o.on?'Account activated: ':'Account deactivated: ')+o.name,'users',el.dataset.t);render();return}
 if(a==='logout'){S.out=true;render();return}
 if(a==='again'){S.out=false;S.page='dash';S.anim=true;render()}});
document.addEventListener('input',function(e){var t=e.target;if(t.dataset.q){S.f.q=t.value;S.pg=1;resUpdate()}});
document.addEventListener('change',function(e){var t=e.target,k=t.dataset.f;
 if(k){S.f[k]=t.value;S.pg=1;resUpdate();return}
 if(t.dataset.asg){var s=by(DB.sub,t.dataset.asg);s.fac=t.value||null;logAdd(s.fac?'Faculty assigned: '+nm(DB.fac,s.fac)+' → '+s.code+' ('+bLabel(by(DB.batch,s.batch))+')':'Faculty unassigned from '+s.code,'struct','s');return}
 if(t.dataset.tsel){var s2=by(DB.sub,t.dataset.tsel);s2.tpl=t.value;logAdd('Record template changed for '+s2.code+': '+nm(DB.tpl,s2.tpl),'struct','t');return}
 if(t.dataset.imp){var f=t.files[0],box=document.getElementById('imp'),b=document.getElementById('impb'),er=document.getElementById('err');S.imp=null;box.innerHTML='';er.textContent='';b.disabled=true;b.textContent='Confirm Import';document.getElementById('fn').textContent=f?f.name:'No file chosen';if(!f)return;box.innerHTML='<p class="none">Reading file…</p>';
  readSheet(f).then(function(d){if(!d.length)throw new Error('The file is empty.');S.imp={kind:t.dataset.imp==='imp'?'stu':'fac',file:f.name,data:d,rows:[]};impBuild()}).catch(function(x){box.innerHTML='';er.textContent=x.message});return}
 if(t.name==='batch'&&S.imp&&S.imp.kind==='stu'&&t.closest('.mb')){impBuild()}});
document.addEventListener('submit',function(e){e.preventDefault();var m=S.modal;if(!m)return;var fd=new FormData(e.target),g=function(n){return String(fd.get(n)||'').trim()},E=function(x){document.getElementById('err').textContent=x},t=m.t,id=m.id,o;
 if(t==='stu'){if(DB.stu.some(function(x){return x.reg.toLowerCase()===g('reg').toLowerCase()&&x.id!==id}))return E('This register number already exists.');
  o=id?by(DB.stu,id):{id:nid('u'),on:1,at:now()};Object.assign(o,{name:g('name'),reg:g('reg'),email:g('email'),batch:g('batch')});if(!id)DB.stu.push(o)}
 else if(t==='fac'){if(DB.fac.some(function(x){return g('email')&&x.email.toLowerCase()===g('email').toLowerCase()&&x.id!==id}))return E('A faculty member with this email already exists.');
  o=id?by(DB.fac,id):{id:nid('f'),on:1,at:now()};Object.assign(o,{name:g('name'),email:g('email'),role:g('role')});if(!id)DB.fac.push(o)}
 else if(t==='batch'){if(DB.batch.some(function(x){return x.prog===g('prog')&&x.year===g('year')&&x.id!==id}))return E('This batch already exists for the programme.');
  o=id?by(DB.batch,id):{id:nid('b')};Object.assign(o,{prog:g('prog'),year:g('year')});if(!id)DB.batch.push(o);logAdd((id?'Academic batch updated: ':'Academic batch added: ')+bLabel(o),'struct','b')}
 else if(t==='sub'){if(DB.sub.some(function(x){return x.code.toLowerCase()===g('code').toLowerCase()&&x.batch===g('batch')&&x.id!==id}))return E('This subject code already exists in the batch.');
  o=id?by(DB.sub,id):{id:nid('s')};Object.assign(o,{code:g('code'),name:g('name'),batch:g('batch'),sem:parseInt(g('sem'),10)||1,fac:g('fac')||null,tpl:g('tpl')});if(!id)DB.sub.push(o);logAdd((id?'Subject updated: ':'Subject added: ')+o.code+' · '+o.name,'struct','s')}
 else if(t==='tpl'){o=id?by(DB.tpl,id):{id:nid('t')};Object.assign(o,{name:g('name'),sec:g('sec')});if(!id)DB.tpl.push(o);logAdd((id?'Record template updated: ':'Record template added: ')+o.name,'struct','t')}
  else{if(!S.imp||!S.imp.rows.length)return;var ok=S.imp.rows.filter(function(x){return x.st==='ok'}),stu=S.imp.kind==='stu';if(!ok.length)return;
  ok.forEach(function(r){if(stu)DB.stu.push({id:nid('u'),name:r.name,reg:r.reg,email:r.email,batch:r.bid,on:1,at:now()});else DB.fac.push({id:nid('f'),name:r.name,email:r.email,role:r.role,on:1,at:now()})});
  logAdd('Imported '+ok.length+(stu?' students':' faculty members'),'users',stu?'stu':'fac');S.pv=stu?'stu':'fac';S.impDone={n:ok.length,skip:S.imp.rows.length-ok.length};S.imp=null;render();return}
 S.modal=null;S.imp=null;render()});
document.addEventListener('keydown',function(e){if(e.key!=='Escape')return;if(S.modal){S.modal=null;S.imp=null;S.impDone=null;render()}else if(S.detail)closeD()});
render();
