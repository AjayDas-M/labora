var LOGO='assets/logo.png';
/* ---- Data layer ----
   Stands in for the LABORA database / REST API. Every figure in the UI is computed from these records;
   no statistic is hard-coded. Swap DB for API calls when connecting the real backend. */
var DB={
prog:[{id:'mca',code:'MCA',name:'Master of Computer Applications'},{id:'msc',code:'MSc',name:'MSc Computer Science (Data Analytics)'}],
batch:[{id:'b1',prog:'mca',year:'2025–2027'},{id:'b2',prog:'mca',year:'2026–2028'},{id:'b3',prog:'msc',year:'2025–2027'},{id:'b4',prog:'msc',year:'2026–2028'}],
tpl:[{id:'t1',name:'Standard lab record',sec:'Aim, Algorithm, Source code, Output, Result'},{id:'t2',name:'Data analytics record',sec:'Objective, Dataset, Method, Code, Output, Inference'}],
fac:[{id:'f1',name:'Dr. Anita Menon',email:'anita.menon@example.edu',role:'Associate Professor',on:1,at:'2026-06-15T10:00'},{id:'f2',name:'Prof. Rahul Nair',email:'rahul.nair@example.edu',role:'Assistant Professor',on:1,at:'2026-06-15T10:05'},{id:'f3',name:'Ms. Divya Krishnan',email:'divya.krishnan@example.edu',role:'Lab Instructor',on:1,at:'2026-06-15T10:10'},{id:'f4',name:'Dr. Suresh Pillai',email:'suresh.pillai@example.edu',role:'Professor',on:1,at:'2026-06-16T09:30'},{id:'f5',name:'Ms. Lakshmi Varma',email:'lakshmi.varma@example.edu',role:'Assistant Professor',on:1,at:'2026-06-16T09:40'},{id:'f6',name:'Prof. Arun Das',email:'arun.das@example.edu',role:'Lab Instructor',on:1,at:'2026-11-20T14:15'}],
sub:[{id:'s1',code:'MCA101',name:'C Programming',batch:'b1',sem:1,fac:'f1',tpl:'t1'},{id:'s2',code:'MCA102',name:'Java Programming',batch:'b1',sem:1,fac:'f2',tpl:'t1'},{id:'s3',code:'MCA103',name:'Python Programming',batch:'b1',sem:2,fac:'f3',tpl:'t1'},{id:'s4',code:'MSC101',name:'Data Analytics Lab',batch:'b3',sem:1,fac:'f4',tpl:'t2'},{id:'s5',code:'MSC102',name:'R Programming',batch:'b3',sem:1,fac:'f5',tpl:'t2'},{id:'s6',code:'MSC103',name:'Machine Learning Lab',batch:'b3',sem:2,fac:null,tpl:'t2'}],
stu:[{id:'u1',name:'Aarav Sharma',reg:'MCA25001',email:'aarav.sharma@student.example.edu',batch:'b1',on:1,at:'2026-07-01T11:00'},{id:'u2',name:'Meera Joseph',reg:'MCA25002',email:'meera.joseph@student.example.edu',batch:'b1',on:1,at:'2026-07-01T11:00'},{id:'u3',name:'Nikhil Das',reg:'MCA25003',email:'nikhil.das@student.example.edu',batch:'b1',on:1,at:'2026-07-01T11:00'},{id:'u4',name:'Sana Fathima',reg:'MSC25001',email:'sana.fathima@student.example.edu',batch:'b3',on:1,at:'2026-07-02T11:00'},{id:'u5',name:'Rohan Menon',reg:'MSC25002',email:'rohan.menon@student.example.edu',batch:'b3',on:1,at:'2026-11-25T16:20'}],
prac:[{id:'p1',sub:'s1',title:'Pointers and arrays',by:'f1',at:'2026-10-05T10:00'},{id:'p2',sub:'s1',title:'File handling in C',by:'f1',at:'2026-10-19T10:00'},{id:'p3',sub:'s2',title:'Inheritance and interfaces',by:'f2',at:'2026-10-12T10:00'},{id:'p4',sub:'s4',title:'Data cleaning with pandas',by:'f4',at:'2026-10-20T10:00'},{id:'p5',sub:'s5',title:'Descriptive statistics in R',by:'f5',at:'2026-10-26T10:00'}],
subm:[{id:'m1',stu:'u1',prac:'p1',st:'approved',at:'2026-10-08T15:10',rev:'f1',rat:'2026-10-09T11:00',fb:'Good use of pointer arithmetic.',code:'#include <stdio.h>\nint main(){int a[3]={1,2,3},*p=a;\nfor(int i=0;i<3;i++)printf("%d ",*(p+i));\nreturn 0;}'},
{id:'m2',stu:'u2',prac:'p1',st:'changes',at:'2026-10-09T12:30',rev:'f1',rat:'2026-10-10T10:20',fb:'Add bounds checks before indexing.',code:'#include <stdio.h>\nint main(){int a[3],*p=a;\nfor(int i=0;i<=3;i++)*(p+i)=i;\nreturn 0;}'},
{id:'m3',stu:'u2',prac:'p1',st:'pending',at:'2026-10-12T17:45',code:'#include <stdio.h>\nint main(){int a[3],*p=a;\nfor(int i=0;i<3;i++)*(p+i)=i;\nreturn 0;}'},
{id:'m4',stu:'u1',prac:'p2',st:'pending',at:'2026-11-04T14:05',code:'#include <stdio.h>\nint main(){FILE*f=fopen("a.txt","w");\nfputs("LABORA",f);fclose(f);return 0;}'},
{id:'m5',stu:'u1',prac:'p3',st:'approved',at:'2026-10-15T16:00',rev:'f2',rat:'2026-10-16T09:50',fb:'Clear class design.',code:'interface Shape{double area();}\nclass Circle implements Shape{public double area(){return Math.PI;}}'},
{id:'m6',stu:'u3',prac:'p3',st:'pending',at:'2026-10-30T13:20',code:'class A{void f(){}}\nclass B extends A{}'},
{id:'m7',stu:'u4',prac:'p4',st:'approved',at:'2026-10-22T11:40',rev:'f4',rat:'2026-10-23T10:15',fb:'Clean handling of missing values.',code:'import pandas as pd\ndf=pd.read_csv("d.csv").dropna()\nprint(df.describe())'},
{id:'m8',stu:'u5',prac:'p5',st:'pending',at:'2026-11-27T10:10',code:'x <- c(4,8,15,16,23,42)\nprint(summary(x))'}],
rec:[{stu:'u1',sub:'s2',at:'2026-10-20T12:00'}],
log:[]};
var PROG=DB.prog,NID=100;
function nid(p){return p+(++NID)}
function now(){var d=new Date(),z=function(n){return('0'+n).slice(-2)};return d.getFullYear()+'-'+z(d.getMonth()+1)+'-'+z(d.getDate())+'T'+z(d.getHours())+':'+z(d.getMinutes())}
function logAdd(x,pg,v){DB.log.unshift({at:now(),x:x,pg:pg,v:v||''})}
function by(a,id){return a.filter(function(o){return o.id===id})[0]}
function fmt(t){var d=new Date(t);return isNaN(d)?'':d.toLocaleDateString('en-GB',{day:'numeric',month:'short',year:'numeric'})}
function cmp(a,b){return a.at<b.at?-1:1}
function pg(id){return by(DB.prog,id)}
function bLabel(b){return pg(b.prog).code+' · '+b.year}
function subsOf(b){return DB.sub.filter(function(s){return s.batch===b})}
function pracsOf(sid){return DB.prac.filter(function(p){return p.sub===sid})}
function nm(a,id,d){var o=by(a,id);return o?o.name:(d||'Unassigned')}
function pst(u,p){var m=DB.subm.filter(function(x){return x.stu===u&&x.prac===p}).sort(cmp);if(!m.length)return'none';return m.some(function(x){return x.st==='approved'})?'approved':m[m.length-1].st}
function att(m){return DB.subm.filter(function(x){return x.stu===m.stu&&x.prac===m.prac&&x.at<=m.at}).length}
function sstat(u){var subs=subsOf(u.batch),pr=[];subs.forEach(function(s){pr=pr.concat(pracsOf(s.id))});var d=pr.filter(function(p){return pst(u.id,p.id)==='approved'}).length;return{subs:subs,pr:pr,done:d,pend:pr.length-d}}
function fstat(f){var subs=DB.sub.filter(function(s){return s.fac===f.id}),ids=subs.map(function(s){return s.id}),
 mine=DB.subm.filter(function(m){var p=by(DB.prac,m.prac);return p&&ids.indexOf(p.sub)>-1});
 return{subs:subs,pr:DB.prac.filter(function(p){return p.by===f.id}),rev:DB.subm.filter(function(m){return m.rev===f.id&&m.st!=='pending'}).sort(cmp).reverse(),pend:mine.filter(function(m){return m.st==='pending'})}}
function fbatches(f){var o=[];fstat(f).subs.forEach(function(s){if(o.indexOf(s.batch)<0)o.push(s.batch)});return o.map(function(b){return by(DB.batch,b)})}
function recSt(u,s){var r=DB.rec.filter(function(x){return x.stu===u.id&&x.sub===s.id})[0],pr=pracsOf(s.id);
 if(r)return'Generated on '+fmt(r.at);if(!pr.length)return'No practicals defined yet';
 var d=pr.filter(function(p){return pst(u.id,p.id)==='approved'}).length;return d===pr.length?'Ready to generate (all practicals approved)':'Not ready · '+d+' of '+pr.length+' practicals approved'}
var SL={approved:['ok','Approved'],pending:['part','Pending review'],changes:['warn','Changes requested'],none:['na','Not submitted']};
function stb(k){return'<span class="st '+SL[k][0]+'">'+SL[k][1]+'</span>'}
function onb(o){return'<span class="st '+(o.on?'ok':'na')+'">'+(o.on?'Active':'Inactive')+'</span>'}
