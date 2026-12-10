// 폰 사용성 점검 (수동 실행, CI 아님): node prototype/chief/phone_check.js [index.html 경로]
// 명령 입력 → 의도 카드까지 탭 수·카드 위치·가려짐·터치 크기를 잰다. 필요: playwright(전역).
const {chromium}=require('playwright');
const file=process.argv[2]||require('path').resolve(__dirname,'index.html');
(async()=>{const b=await chromium.launch();
const mk=async()=>{const p=await b.newPage({viewport:{width:390,height:844},deviceScaleFactor:2,hasTouch:true,isMobile:true});await p.goto('file://'+file);return p;};
const inspect=async p=>p.evaluate(()=>{const s=document.querySelector('#sheet').getBoundingClientRect(),f=document.querySelector('#chatform').getBoundingClientRect();
 return{card:!document.querySelector('#sheet').hidden,inView:s.top>=0&&s.bottom<=innerHeight,overlapBar:s.bottom>f.top,title:document.querySelector('#sheet h3')?.textContent,
 overflowX:document.documentElement.scrollWidth>document.documentElement.clientWidth}});
const out={};
let p=await mk();
// 1) 빠른 버튼: 탭 1번
await p.tap('#quick button[data-q=대기]');out.quick_1tap=await inspect(p);
// 2) 직접 입력: 칸 탭 1 + 글자 + 보내기 탭 1
await p.tap('#chatinput');await p.keyboard.type('승인 #12');await p.tap('#chatform button');out.typed_2taps=await inspect(p);
// 3) 결정 카드 버튼: 스크롤 후 탭 1번 (거절·보류)
for(const [lab,id] of [['거절','reject'],['보류','hold'],['승인','approve']]){p=await mk();
 await p.locator(`button[data-a=${id}]`).first().scrollIntoViewIfNeeded();await p.locator(`button[data-a=${id}]`).first().tap();out['decision_'+lab+'_1tap']=await inspect(p);}
// 4) 잘못된 입력은 거부 안내
p=await mk();await p.tap('#chatinput');await p.keyboard.type('아무 말');await p.tap('#chatform button');out.unknown=await inspect(p);
// 5) 카드 눌러 닫기
await p.tap('#sheet');out.closed=await p.evaluate(()=>document.querySelector('#sheet').hidden);
// 6) 터치 크기
out.tiny=await p.evaluate(()=>[...document.querySelectorAll('button,input,summary')].filter(e=>{const r=e.getBoundingClientRect();return r.width&&(r.height<44||r.width<44)}).length);
console.log(JSON.stringify(out,null,1));await b.close();})();
