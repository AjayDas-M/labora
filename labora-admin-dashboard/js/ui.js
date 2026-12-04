function ini(n){return n.replace(/^(Dr|Prof|Ms|Mr)\.?\s+/,'').split(' ').map(function(w){return w[0]}).slice(0,2).join('').toUpperCase()}
function esc(s){return String(s).replace(/[&<>"]/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]})}
var IC={home:'<rect x="3" y="3" width="7.5" height="7.5" rx="1.5"/><rect x="13.5" y="3" width="7.5" height="7.5" rx="1.5"/><rect x="3" y="13.5" width="7.5" height="7.5" rx="1.5"/><rect x="13.5" y="13.5" width="7.5" height="7.5" rx="1.5"/>',
 layers:'<path d="M12 3l9 5-9 5-9-5z"/><path d="M3 12.5l9 5 9-5"/><path d="M3 17l9 5 9-5"/>',
 people:'<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c0-3.6 2.9-6 6.5-6s6.5 2.4 6.5 6"/><circle cx="17" cy="9" r="2.5"/><path d="M17.5 14.2c2.6.3 4 2.2 4 5.3"/>',
 cal:'<rect x="3.5" y="5" width="17" height="15" rx="2.5"/><path d="M3.5 10h17M8 3v4M16 3v4"/>',
 board:'<path d="M3 4h18M5 4v10h14V4M12 14v4M8 21l4-3 4 3"/>',
 cap:'<path d="M2 9l10-5 10 5-10 5z"/><path d="M6 11.5V16c0 1.5 3 3 6 3s6-1.5 6-3v-4.5"/>',
 user:'<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4 3.6-6 8-6s8 2 8 6"/>',
 search:'<circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/>',out:'<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><path d="M16 17l5-5-5-5"/><path d="M21 12H9"/>',
 menu:'<path d="M4 7h16M4 12h16M4 17h16"/>',x:'<path d="M6 6l12 12M18 6L6 18"/>',arrow:'<path d="M5 12h14"/><path d="M13 6l6 6-6 6"/>',eye:'<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>'};
function ic(k){return '<svg class="i" viewBox="0 0 24 24" aria-hidden="true">'+IC[k]+'</svg>'}

/* ---- State ---- */
var PS=8;
var S={page:'dash',pv:'fac',sv:'b',modal:null,imp:null,f:{q:'',prog:'',year:''},pg:1,detail:null,out:false,anim:false};
var NAV=[['dash','Dashboard'],['struct','Academic Structure'],['users','Users']];
function resetF(){S.f={q:'',prog:'',year:''};S.pg=1}
function match(txt,q){return !q||txt.toLowerCase().indexOf(q.trim().toLowerCase())>-1}

/* ---- Views ---- */
function hdr(){return '<div class="fw"><header class="fnav"><button class="brand" data-a="nav" data-p="dash" aria-label="LABORA home"><img src="'+LOGO+'" alt="LABORA"></button><nav class="links" aria-label="Main">'+NAV.map(function(n){return '<button data-a="nav" data-p="'+n[0]+'"'+(S.page===n[0]?' aria-current="page"':'')+'>'+n[1]+'</button>'}).join('')+'</nav><div class="user"><span class="av" aria-hidden="true">A</span><b>Admin</b><button class="btn sec sm" data-a="logout" aria-label="Log out">'+ic('out')+'<span>Log out</span></button></div></header></div><div class="fws" aria-hidden="true"></div>'}
function deco(){return '<svg class="kd a" viewBox="0 0 120 120" aria-hidden="true"><circle cx="60" cy="60" r="54"/><circle cx="60" cy="60" r="38"/><circle cx="60" cy="60" r="22"/></svg><svg class="kd b" viewBox="0 0 120 120" aria-hidden="true"><circle cx="60" cy="60" r="54"/><circle cx="60" cy="60" r="34"/></svg>'}
function sel(id,label,opts,val){return '<select data-f="'+id+'" aria-label="'+label+'"><option value="">'+label+'</option>'+opts.map(function(o){return '<option value="'+esc(o[0])+'"'+(String(val)===String(o[0])?' selected':'')+'>'+esc(o[1])+'</option>'}).join('')+'</select>'}
var PO=PROG.map(function(p){return [p.id,p.code]}),YO=function(){return YRS.map(function(y){return [y,y]})};
function pager(n){var pages=Math.max(1,Math.ceil(n/PS)),p=Math.min(S.pg,pages),a=n?(p-1)*PS+1:0,b=Math.min(n,p*PS),btns='';
 for(var i=1;i<=pages;i++)btns+='<button data-a="pg" data-n="'+i+'"'+(i===p?' aria-current="page"':'')+' aria-label="Page '+i+'">'+i+'</button>';
 return '<div class="foot"><span>Showing '+a+'–'+b+' of '+n+'</span><div class="pager"><button data-a="pg" data-n="'+(p-1)+'"'+(p<=1?' disabled':'')+'>Previous</button>'+btns+'<button data-a="pg" data-n="'+(p+1)+'"'+(p>=pages?' disabled':'')+'>Next</button></div></div>'}
function table(cols,rows,empty){if(!rows.length)return empty;var p=Math.min(S.pg,Math.max(1,Math.ceil(rows.length/PS))),sl=rows.slice((p-1)*PS,p*PS);
 return '<div class="tw"><table><thead><tr>'+cols.map(function(c){return '<th>'+c+'</th>'}).join('')+'</tr></thead><tbody>'+sl.join('')+'</tbody></table></div>'+pager(rows.length)}
function emptyBox(t,d){return '<div class="empty"><b>'+t+'</b><p>'+d+'</p><button class="btn sm" data-a="clear">Clear search and filters</button></div>'}
function badges(a,none){return a.length?'<div class="badges">'+a.map(function(x){return '<span class="badge">'+esc(x)+'</span>'}).join('')+'</div>':'<span class="none">'+none+'</span>'}
function who(av,n,sub){return '<td class="first" data-l=""><div class="who"><span class="av" aria-hidden="true">'+av+'</span><div><b>'+esc(n)+'</b>'+(sub?'<small>'+esc(sub)+'</small>':'')+'</div></div></td>'}
function list(a,f,none){return a.length?a.map(f).join(''):'<div class="mini">'+none+'</div>'}
function bye(){return '<main class="bye"><div><img src="'+LOGO+'" alt="LABORA"><h2>You’ve signed out</h2><p>Sign in again to continue.</p><button class="btn" data-a="again">Sign in again</button></div></main>'}
var RO=window.ResizeObserver?new ResizeObserver(function(){setNH()}):null;
function setNH(){var f=document.querySelector('.fw');if(f)document.documentElement.style.setProperty('--navh',f.offsetHeight+'px')}
window.addEventListener('resize',setNH);
function render(){var app=document.getElementById('app');if(S.out){app.innerHTML=bye();return}
 var pg={dash:dash,struct:struct,users:users}[S.page]();
 app.innerHTML=hdr()+'<main class="content'+(S.anim?' pg-in':'')+'">'+pg+'</main>'+drawer()+modal();S.anim=false;
 setNH();if(RO){RO.disconnect();var f=document.querySelector('.fw');if(f)RO.observe(f)}}
function goPage(p,v){S.page=p;if(p==='users'&&v)S.pv=v;if(p==='struct'&&v)S.sv=v;resetF();S.detail=null;S.anim=true;render();window.scrollTo(0,0)}
function resUpdate(){var r=document.getElementById('res');if(r)r.innerHTML=S.page==='struct'?structRes():usersRes()}
