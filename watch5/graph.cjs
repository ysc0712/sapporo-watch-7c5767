const {chromium}=require('playwright-core'),robots=require('robots-parser');
const url='https://flight.naver.com/';
let stage='시작',browser,stop='',hits=0,blocked=0;
const log=s=>console.log('GRAPH | '+s);
const step=s=>{if(stop)throw Error();stage=s;log(s)};
const ensure=x=>{if(!x||stop)throw Error()};
function problem(reason){stop=reason;throw Error()}
function diagnostic(e){
 const s=String(e?.message||'')+' '+String(e?.cause?.code||'');
 if(/ENOTFOUND|EAI_AGAIN|ERR_NAME_NOT_RESOLVED/i.test(s))return 'DNS 주소 확인 실패';
 if(/certificate|CERT_|TLS|SSL/i.test(s))return 'TLS 인증서 또는 보안 연결 오류';
 if(/ECONNRESET|socket hang up|ERR_CONNECTION_RESET/i.test(s))return '연결 재설정';
 if(/ECONNREFUSED|ERR_CONNECTION_REFUSED/i.test(s))return '연결 거부';
 if(/ETIMEDOUT|timeout|timed out/i.test(s)||e?.name==='TimeoutError')return '시간 초과';
 if(/strict mode violation/i.test(s))return '대상 여러 개';
 if(/closed/i.test(s))return '창 닫힘';
 return '요청 처리 오류';
}
async function policy(request){
 step('탐색 규칙 요청');
 const start=Date.now();
 let res;
 try{res=await request.get(url+'robots.txt',{maxRedirects:0,timeout:35000,failOnStatusCode:false})}
 catch(e){problem('탐색 규칙 '+diagnostic(e)+' · '+Math.round((Date.now()-start)/1000)+'초')}
 const status=res.status();
 log('탐색 규칙 HTTP '+status+' · '+Math.round((Date.now()-start)/1000)+'초');
 if(status!==200){
   const cause=status===429?'요청 한도':status===401||status===403?'접근 제한':status>=500?'서버 응답 오류':status>=300&&status<400?'리디렉션':'응답 오류';
   problem('탐색 규칙 '+cause+' HTTP '+status);
 }
 step('탐색 규칙 문서 확인');
 const txt=(await res.text()).replace(/^\uFEFF/,'');
 if(/<html|<!doctype|captcha|비정상적인 접근/i.test(txt))problem('탐색 규칙 대신 웹페이지 또는 인증 화면 수신');
 if(!/^\s*user-agent:\s*\*\s*(?:#.*)?$/im.test(txt))problem('공통 탐색 규칙 없음');
 step('메인 허용 경로 확인');
 const rules=robots(url+'robots.txt',txt);
 for(const agent of ['SapporoFareWatch','Chrome']){
   const allowed=rules.isAllowed(url,agent);
   if(allowed!==true)problem(allowed===false?'메인 경로 불허':'메인 경로 판단 불가');
 }
 log('메인 경로 확인 완료');
 return rules;
}
async function run(){
 const day=new Date(Date.now()+32400000).toISOString().slice(0,10);
 ensure(day<'2027-01-28');
 step('브라우저 시작');
 browser=await chromium.launch({channel:'chrome',headless:false});
 const context=await browser.newContext({locale:'ko-KR',timezoneId:'Asia/Seoul',viewport:{width:1920,height:1440},serviceWorkers:'block'});
 const rules=await policy(context.request);
 const p=await context.newPage();
 p.setDefaultTimeout(9000);
 const halt=why=>{if(!stop){stop=why;void context.close().catch(()=>{})}};
 await context.route('**/*',async route=>{
  const r=route.request(),u=new URL(r.url());
  if(++hits>450)halt('진단 요청 상한');
  if(stop||r.isNavigationRequest()&&r.frame()===p.mainFrame()&&u.href!==url||
    u.origin===new URL(url).origin&&['xhr','fetch','document'].includes(r.resourceType())&&['SapporoFareWatch','Chrome'].some(a=>rules.isAllowed(u.href,a)!==true)){
    blocked++;return route.abort().catch(()=>{});
  }
  await route.continue().catch(()=>{});
 });
 context.on('response',r=>{if([401,403,429].includes(r.status())&&new URL(r.url()).hostname.endsWith('naver.com'))halt('접근 중지 HTTP '+r.status())});
 let phase='초기';
 const phases=new Map(),statuses=new Map(),navIds=new Set();
 const cdp=await context.newCDPSession(p);
 cdp.on('Network.requestWillBeSent',e=>{
   phases.set(e.requestId,phase);
   const host=new URL(e.request.url).hostname;
   if(host==='naver.com'||host.endsWith('.naver.com'))navIds.add(e.requestId);else navIds.delete(e.requestId);
   statuses.delete(e.requestId);
 });
 cdp.on('Network.responseReceivedExtraInfo',e=>{
   if(!phases.has(e.requestId))return;
   statuses.set(e.requestId,e.statusCode);
   if(navIds.has(e.requestId)&&[401,403,429].includes(e.statusCode))halt('접근 중지 HTTP '+e.statusCode);
 });
 function forget(id){phases.delete(id);statuses.delete(id);navIds.delete(id)}
 cdp.on('Network.loadingFinished',e=>forget(e.requestId));
 cdp.on('Network.loadingFailed',e=>{
   const start=phases.get(e.requestId)||'미상';
   const status=statuses.get(e.requestId)||'미확인';
   const scope=navIds.has(e.requestId)?'네이버':'기타';
   forget(e.requestId);
   if(!e.corsErrorStatus)return;
   const code=e.corsErrorStatus.corsError;
   const kind=['XHR','Fetch','Preflight'].includes(e.type)?e.type.toUpperCase():'기타';
   add('CORS '+scope+' HTTP '+status+' '+start+' 시작 '+kind+' '+(/^[a-zA-Z0-9]{1,70}$/.test(code)?code.toUpperCase():'UNKNOWN'));
 });
 await cdp.send('Network.enable');
 const counters=new Map();
 const add=k=>counters.set(k,(counters.get(k)||0)+1);
 const trackNav=r=>['xhr','fetch','script'].includes(r.resourceType())&&/(^|\.)naver\.com$/.test(new URL(r.url()).hostname);
 p.on('requestfailed',r=>{
   if(!trackNav(r))return;
   const e=r.failure()?.errorText||'';
   const code=e.match(/^net::(ERR_[A-Z_0-9]{1,64})$/)?.[1]||'UNKNOWN';
   add((r.resourceType()==='script'?'스크립트 ':'비동기 ')+code);
 });
 p.on('response',r=>{if(trackNav(r.request())&&r.status()>=400)add('HTTP '+r.status())});
 p.on('pageerror',()=>add('화면 스크립트 예외'));
 p.on('console',m=>{
   if(m.type()!=='error')return;
   const s=m.text();
   if(/CORS policy|Access-Control-Allow-Origin/i.test(s))add('CORS 오류');
   else if(/Content Security Policy/i.test(s))add('CSP 오류');
   else if(/certificate|ERR_CERT/i.test(s))add('인증서 오류');
 });
 function checkpoint(s){
   log(s+' · '+([...counters].map(([k,v])=>k+' '+v).join(' · ')||'관측 오류 없음'));
   counters.clear();
 }
 async function inspectMenu(s){
   if(stop)return;
   if(!await input.isVisible()){log(s+" · 입력창 닫힘");checkpoint(s+" 오류");return}
   const info=await input.evaluate(el=>{
     const visible=e=>!!e.getClientRects().length&&getComputedStyle(e).visibility!=='hidden';
     const root=el.parentElement.parentElement.parentElement;
     const txt=root.innerText.replace(/\s/g,'');
     return [Array.from(root.querySelectorAll('button,[role=option]')).filter(visible).length,
       +txt.includes('주요도시'),+txt.includes('삿포로'),+txt.includes('치토세'),+/불러오는중|Loading/i.test(txt),
       +/검색결과가없|검색된결과가없|일치하는결과가없/.test(txt)];
   }).catch(()=>null);
   if(info)log(s+' · 버튼 '+info[0]+' · 주요도시 '+info[1]+' · 삿포로 '+info[2]+' · 치토세 '+info[3]+' · 로딩 '+info[4]+' · 빈결과 '+info[5]);
   else log(s+' · 입력창 사라짐');
   checkpoint(s+' 오류');
 }
 step('네이버 항공권 메인');
 const response=await p.goto(url,{waitUntil:'domcontentloaded',timeout:40000});
 log('메인 HTTP '+(response?.status()||0));ensure(response?.ok()&&p.url()===url);
 const button=name=>p.getByRole('button',{name});
 const click=async l=>{ensure(!stop);await l.first().click()};
 const text=async()=> (await p.locator('body').innerText()).replace(/\s/g,'');
 const seoul=/^서울\s*ICN\s*,\s*GMP\s*\(모든\s*공항\)$/;
 const single=/^삿포로\s*CTS\s*(?:신)?치토세공항$/;
 const group=/^삿포로\s*CTS\s*,\s*OKD\s*\(모든\s*공항\)$/;
 const choice=/^(?:신)?치토세공항\s*CTS(?:\s*이벤트)?(?:\s*삿포로\s*\/\s*일본)?$/;
 const menu=/^삿포로(?:\s*이벤트)?$/;
 const input=p.getByPlaceholder(/^국가\s*,\s*도시\s*,\s*공항명\s*검색$/).filter({visible:true});
 const stats={응답:0,브라우저응답중오류:0,취소:0,시간초과:0,연결실패:0,기타실패:0};
 const track=r=>['xhr','fetch'].includes(r.resourceType())&&/(^|\.)naver\.com$/.test(new URL(r.url()).hostname);
 p.on('response',r=>{if(track(r.request()))stats[r.status()>=400?'브라우저응답중오류':'응답']++});
 p.on('requestfailed',r=>{
   if(!track(r))return;
   const s=r.failure()?.errorText||'';
   stats[/ABORTED/.test(s)?'취소':/TIMED_OUT/.test(s)?'시간초과':/CONNECTION|NAME_NOT_RESOLVED|NETWORK/.test(s)?'연결실패':'기타실패']++;
 });
 const report=()=>log('네이버 비동기 집계 · '+Object.entries(stats).map(([k,v])=>k+' '+v).join(' · '));
 const guard=async()=>{if(stop)throw Error();if(/자동입력방지|비정상적인접근|보안문자|접근이제한/.test(await text()))problem('접근 확인 화면')};
 const wait=async(l,timeout)=>{try{await l.first().waitFor({timeout});return true}catch(e){if(stop||e.name!=='TimeoutError')throw e;await guard();return false}};
 step('서울 ICN GMP 기본 출발지 확인');
 await button(seoul).waitFor({timeout:18000});
 step('메인 로딩 대기');
 await p.waitForLoadState('load',{timeout:20000});
 const layer=p.locator('.FullscreenPopup_layer:visible').filter({has:p.locator('button.FullscreenPopup_suspend',{hasText:/7일간\s*보지\s*않기/})});
 let closedAds=0;
 async function closeKnownAd(){
   if(!await layer.count())return false;
   await guard();
   if(p.url()!==url||await layer.count()!==1||closedAds>=3)problem('광고 화면 확인 필요');
   const closeAd=layer.locator('button.FullscreenPopup_close[type="button"][aria-label="닫기"]');
   if(await closeAd.count()!==1||await layer.locator('input,form,[role="alertdialog"]').count())problem('광고 닫기 대상 불명확');
   log('광고 감지 · '+stage);
   try{
     await closeAd.click({timeout:3000});
     await layer.waitFor({state:'hidden',timeout:4000});
   }catch(e){if(await layer.count())problem('광고 닫기 실패')}
   log('광고 사라짐 확인 · 누적 '+(++closedAds)+'회');
   return true;
 }
 await closeKnownAd();
 await p.addLocatorHandler(layer,closeKnownAd);
 async function dismissAd(){
   if(!await layer.count())return;
   await p.removeLocatorHandler(layer);
   try{await closeKnownAd()}finally{if(!stop)await p.addLocatorHandler(layer,closeKnownAd)}
 }
 const buttons=pattern=>button(pattern).filter({visible:true});
 const open=async()=>{
   await buttons(/^도착지/).click({timeout:7000});
   log('공항 검색칸 '+await input.count()+' · 전체 입력칸 '+await p.getByRole('textbox').count());
   await input.waitFor({timeout:9000});
   await guard();
 };
 let allAirports=false;
 try{
   step('도착지 열기');
   phase='목록';
   await open();
   const panel=input.locator('../../..');
   const within=r=>panel.getByRole('button',{name:r}).filter({visible:true});
   const city=within(menu);
   const cts=within(choice).or(panel.getByRole('option',{name:choice}));
   step('공항 창 안의 삿포로 기본 목록 확인');
   const found=await wait(city,15000);
   await inspectMenu('기본 목록');
   await guard();
   if(found){
     step('기본 목록의 삿포로 선택');
     await city.click();
     allAirports=true;
   }else{
     step('도착지 CTS 검색');
     phase='검색';
     await input.fill('CTS');
     ensure((await input.inputValue()).trim().toUpperCase()==='CTS');
     const match=await wait(cts,12000);
     await inspectMenu('검색 후');
     await guard();
     if(!match)problem('공항 창에 기본 삿포로와 CTS 검색 후보 모두 없음');
     step('치토세 단일 공항 선택');
     await cts.click();
   }
   step('도착 공항 범위 확인');
   await button(allAirports?group:single).waitFor({timeout:12000});
   log(allAirports?'진단 범위 서울 전체 출발 · 삿포로 CTS OKD 포함':'진단 범위 서울 전체 출발 · 치토세 CTS 단독');
 }finally{phase='그래프';report();checkpoint("도착지 완료")}
 const expected=allAirports?'서울(모든공항)삿포로(모든공항)':'서울(모든공항)삿포로CTS';
 try{
 step('메인 직항 표시 확인');
 const direct=p.getByRole('checkbox',{name:'직항만',exact:true}).filter({visible:true});
 if(await direct.count()===1){
   const initial=await direct.getAttribute('aria-checked').catch(()=>null);
   log('메인 직항 '+(initial==='true'?'선택됨':initial==='false'?'해제됨':'미확인'));
 }
 step('날짜 창 확인');
 const graphTab=p.getByRole('tab',{name:'가격그래프',exact:true});
 const dateBtn=buttons(/^(가는\s*날|\d{1,2}\.\d{1,2}\.[일월화수목금토])$/);
 const selected=async()=>await graphTab.isVisible()&&await graphTab.getAttribute('aria-selected')==='true';
 for(let i=0;i<2;i++){
   await guard();
   await dismissAd();
   if(await selected())break;
   if(!await graphTab.isVisible()){
     step('가는 날 버튼 확인');
     await dateBtn.waitFor({timeout:9000});
     step('가는 날 클릭');
     await dateBtn.click({timeout:15000});
   }
   step('가격그래프 탭 표시 대기');
   if(!await wait(graphTab,9000)){
     log('탭 미표시 · 날짜 버튼 '+await dateBtn.count()+'개 · 보이는 광고 '+await layer.count()+'개');
     if(!i){log('날짜 창 상태 재확인');continue}
     problem('날짜 창에서 가격그래프 탭 미확인');
   }
   if(!await selected()){
     step('가격그래프 탭 클릭');
     await graphTab.click({timeout:15000});
   }
   step('가격그래프 전환 확인');
   if(await wait(p.locator('[role="spinbutton"]:visible'),10000))break;
   if(i||await selected())problem('가격그래프 일정 조절기 미표시');
 }
 await dismissAd();
 step('일정 조절기 표시 대기');
 const spin=p.locator('[role="spinbutton"]').filter({visible:true});
 const snapshot=async()=>p.evaluate(()=>{
   const shown=e=>e.getClientRects().length&&getComputedStyle(e).visibility!=='hidden';
   const group=[...document.querySelectorAll('[role="spinbutton"]')].filter(shown);
   const el=group[0];
   const t=document.body.innerText.replace(/\s/g,'').split('가격그래프').at(-1).split('항공권검색')[0];
   return {count:group.length,value:Number(el?.getAttribute('aria-valuenow'))||0,
     label:Number(el?.parentElement?.innerText.replace(/\s/g,'').match(/(\d+)일일정/)?.[1])||0,
     busy:/가져오는중|불러오는중/.test(t),chart:t.includes('만원'),
     buttons:el?.querySelectorAll('button').length||0};
 });
 const summary=a=>'조절기 '+a.count+'개 · 설정값 '+a.value+'일 · 표시 '+a.label+'일 · 버튼 '+a.buttons+'개 · 로딩 '+Number(a.busy)+' · 가격 눈금 '+Number(a.chart);
 async function stableDay(target,ms){
   const end=Date.now()+ms;
   let prev,stable=0,a;
   do{
     await guard();
     a=await snapshot();
     const ok=a.count===1&&a.value===a.label&&a.value>=1&&a.value<=15&&a.buttons===2&&!a.busy&&(target===0||target===a.value);
     stable=ok?(prev===a.value?stable+1:1):0;
     if(stable>=3){log(summary(a));return a.value}
     prev=a.value;
     await p.waitForTimeout(350);
   }while(Date.now()<end);
   log(summary(a));
   problem(stage+' · 대기 만료');
 }
 let duration=await stableDay(0,30000);
 for(let i=0;duration!==4&&i<11;i++){
   const up=duration<4,next=duration+(up?1:-1);
   step('일정 '+duration+'일에서 '+next+'일 변경 준비');
   const control=spin.locator('button').nth(up?1:0);
   await control.scrollIntoViewIfNeeded({timeout:6000});
   await control.click({trial:true,timeout:8000});
   const before=await snapshot();
   if(before.value!==duration||before.busy||before.label!==duration){
     duration=await stableDay(0,15000);
     continue;
   }
   step('일정 '+(up?'늘리기':'줄이기')+' 클릭');
   await control.click({timeout:8000});
   step(next+'일 표시와 설정값 확인');
   duration=await stableDay(next,30000);
 }
 if(duration!==4)problem('4일 일정 미확인');
 log('3박 4일 확인 완료');
 step('그래프 직항과 노선 확인');
 const flag=p.getByRole('checkbox',{name:'직항',exact:true}).filter({visible:true});
 const checked=async()=>{
   const state=await flag.getAttribute('aria-checked',{timeout:6000});
   if(!['true','false'].includes(state))problem('그래프 직항 상태 미확인');
   return state==='true';
 };
 await dismissAd();
 step('그래프 직항 표시 대기');
 await flag.waitFor({state:'visible',timeout:12000});
 if(!await checked()){
   step('그래프 직항 선택');
   await flag.click();
   step('그래프 직항 반영 대기');
   await flag.and(p.locator('[aria-checked="true"]')).waitFor({state:'visible',timeout:10000});
 }
 if(!await checked())problem('그래프 직항 선택 미반영');
 log('그래프 직항 선택 확인');
 step('직항 적용 후 4일 일정 재확인');
 await stableDay(4,20000);
 step('그래프 가격 로딩');
 await p.waitForFunction(expected=>{
   const s=document.body.innerText.replace(/\s/g,'').split('가격그래프').at(-1).split('항공권검색')[0];
   return s.includes(expected)&&s.includes('4일일정')&&/성인1명,?일반석/.test(s)&&s.includes('만원')&&!s.includes('가져오는중');
 },expected,{timeout:30000});
 step('가격 눈금 위치 확인');
 const zero=p.getByText(/^0\s*원$/).first();
 await zero.evaluate(el=>el.scrollIntoView({block:'center'}));
 ensure(await button(seoul).isVisible()&&await button(allAirports?group:single).isVisible()&&await checked());
 await dismissAd();
 checkpoint('그래프 로딩');step('양방향 판독');
 const result=await p.evaluate(async(expected)=>{
 const id='sp-graph-reader';
 if(document.getElementById(id))return;
 const box=document.createElement('div');box.id=id;
 box.style.cssText='position:fixed;top:12px;left:10px;z-index:2147483647;width:322px;max-width:40vw';
 const shadow=box.attachShadow({mode:'closed'});box.style.display='none';
 shadow.innerHTML='<section style="background:#0e3049;color:white;font:14px/1.65 sans-serif;padding:18px;border-radius:16px;box-shadow:0 5px 30px #0004"><button style="float:right;color:white;background:none;border:1px solid #fff7;border-radius:6px;cursor:pointer">닫기</button><b>삿포로 · 그래프 검사 2</b><div style="color:#9beadd">참고가 전용 · 검사 결과는 이 창에서만 표시</div><pre style="font:inherit;color:white;background:none;white-space:pre-wrap;max-height:55vh;overflow:auto"></pre></section>';
 document.body.append(box);
 shadow.querySelector('button').onclick=()=>box.remove();
 const say=s=>shadow.querySelector('pre').textContent=s;
 const pause=n=>new Promise(r=>setTimeout(r,n));
 const clean=s=>s.replace(/\s/g,'');
 const text=()=>clean(document.body.innerText);
 const readGraph=()=>text().split('가격그래프').at(-1).split('항공권검색')[0];
 const rect=e=>e.getBoundingClientRect();
 const visible=e=>rect(e).width>0&&rect(e).height>0&&getComputedStyle(e).visibility==='visible';
 const monthDay=d=>d.toISOString().slice(5,10).replace('-','/');
 function parse(s){
  const dates=[...s.matchAll(/(20\d\d)\.(\d{1,2})\.(\d{1,2})\.?([일월화수목금토])~(20\d\d)\.(\d{1,2})\.(\d{1,2})\.?([일월화수목금토])/g)];
  const prices=[...s.matchAll(/왕복([1-9]\d{0,2}(?:,\d{3})+|[1-9]\d{4,})원/g)];
  if(dates.length!==1||prices.length!==1)return;
  const m=dates[0],day=i=>new Date(Date.UTC(+m[i],+m[i+1]-1,+m[i+2]));
  const a=day(1),b=day(5);
  if(b-a!==259200000||[1,5].some(i=>day(i).getUTCMonth()+1!==+m[i+1]||'일월화수목금토'[day(i).getUTCDay()]!==m[i+3]))return;
  if(a<Date.UTC(2026,11,1)||b>Date.UTC(2027,0,31))return;
  return {key:a.getTime(),label:monthDay(a)+' → '+monthDay(b),price:+prices[0][1].replace(/,/g,'')};
 }
 const day=86400000,now=new Date(Date.now()+9*3600000);
 const start=Math.max(Date.UTC(2026,11,1),Date.UTC(now.getUTCFullYear(),now.getUTCMonth(),now.getUTCDate()+1));
 const end=Date.UTC(2027,0,28);
 const dates=[];
 for(let k=start;k<=end;k+=day)dates.push(k);
 if(!dates.length)return say('추적 기간이 끝났어요.');
 const initial=text();
 const route=s=>s.includes('서울ICN,GMP')&&s.includes('삿포로CTS')&&s.includes('삿포로CTS,OKD')===expected.endsWith('(모든공항)')?expected:'';
 const label=route(initial);
 const rows=new Map(),conflicts=new Set();
 let pages=0, reason='';
 const guard=()=>{
  if(!box.isConnected)throw Error('중지');
  if(document.hidden)throw Error('탭이 숨겨져 중단했어요.');
  const s=text();
  if(/비정상적인접근|자동입력방지|접근이제한|요청이너무많|보안문자/.test(s))throw Error('접근 확인 화면에서 중단했어요.');
  if(!/성인1명,?일반석/.test(readGraph())||!readGraph().includes(expected)||!label||route(s)!==label||!s.includes('4일일정')||!s.includes('가격그래프'))throw Error('서울 → 삿포로, 가격그래프 4일 일정을 확인하세요.');
 };
 function locate(){
  guard();
  const marker=[...document.body.querySelectorAll('*')].find(e=>!e.children.length&&clean(e.textContent)==='0원'&&visible(e));
  if(!marker)throw Error('0원 눈금을 찾지 못했어요.');
  let g=marker;
  while(g&&!(rect(g).width>300&&rect(g).height>120&&clean(g.innerText||'').includes('만원')))g=g.parentElement;
  if(!g||g===document.body)throw Error('그래프 영역을 구분할 수 없어요.');
  const base=rect(marker),bounds=rect(g),y=base.top+base.height/2-8;
  if(y<0||y>=innerHeight||bounds.right>innerWidth)throw Error('그래프 전체가 보이도록 스크롤해 주세요.');
  return {g,y,left:Math.ceil(base.right+5),right:bounds.right-3};
 }
 function arrow(dir){
  const {g,left,right,y}=locate();
  let root=g;
  for(let i=0;i<4&&root&&root!==document.body;i++,root=root.parentElement){
   const matches=[...root.querySelectorAll('button,[role="button"]')].filter(e=>{
    const r=rect(e),x=r.left+r.width/2,h=r.top+r.height/2;
    const name=clean(e.getAttribute('aria-label')||e.title||e.textContent||'');
    return visible(e)&&!e.disabled&&!e.closest('a,form button[type=submit]')&&e.getAttribute('aria-disabled')!=='true'&&
     (dir>0?/^다음(날짜|기간|일정|보기)?$/:/^이전(날짜|기간|일정|보기)?$/).test(name)&&
     Math.abs(x-(dir>0?right:left))<65&&h<y&&h>rect(g).top&&e.contains(document.elementFromPoint(x,h));
   });
   if(matches.length===1)return matches[0];
   if(matches.length>1)return;
  }
 }
 let midAds=0;
 async function clearGraphAd(){
   const active=()=>Array.from(document.querySelectorAll('.FullscreenPopup_layer')).filter(visible);
   const ads=active();
   if(!ads.length)return;
   guard();
   const ad=ads[0],close=ad.querySelectorAll('button.FullscreenPopup_close[type="button"][aria-label="닫기"]');
   if(location.href!=='https://flight.naver.com/'||ads.length!==1||midAds>=3||close.length!==1||!visible(close[0])||
      !/7일간\s*보지\s*않기/.test(ad.querySelector('button.FullscreenPopup_suspend')?.innerText||'')||
      ad.querySelector('input,form,[role="alertdialog"]'))throw Error('광고 화면 확인 필요');
   const r=rect(close[0]);
   if(!close[0].contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2)))throw Error('광고 닫기 대상 확인 필요');
   close[0].click();
   for(let j=0;j<30&&active().length;j++)await pause(100);
   if(active().length)throw Error('광고 닫기 실패');
   midAds++;
   guard();
 }
 async function sweep(reverse,subset){
  await clearGraphAd();
  const {g,y,left,right}=locate(),values=new Map(),bad=new Set();
  const points=subset?[...subset]:[];
  if(!subset)for(let x=left;x<right;x+=7)points.push(x);
  if(reverse)points.reverse();
  let last;
  for(const x of points){
   guard();
   await clearGraphAd();
   const el=document.elementFromPoint(x,y);
   if(!el||!g.contains(el)||el===box)continue;
   for(const type of ['pointerover','mouseover','pointermove','mousemove']){
    const EventClass=type.startsWith('pointer')?PointerEvent:MouseEvent;
    el.dispatchEvent(new EventClass(type,{bubbles:true,clientX:x,clientY:y,pointerType:'mouse'}));
   }
   await pause(subset?110:60);
   const a=parse(readGraph());
   if(!a||last===a.key+'-'+a.price)continue;
   await pause(70);
   const b=parse(readGraph());
   if(!b||a.key!==b.key||a.price!==b.price)continue;
   last=a.key+'-'+a.price;
   if(values.has(a.key)&&values.get(a.key).price!==a.price)bad.add(a.key);
   record(a);values.set(a.key,{...a,x});
   say(label+'\n'+pages+'번째 화면 · '+(reverse?'역방향 대조':'정방향 검사')+' '+values.size+'개\n기존 일치 '+rows.size+' / '+dates.length+'개\n그래프 밖에 마우스를 두세요.');
  }
  for(const k of bad)values.delete(k);
  return values;
 }
 const observed=new Map();
 let repairs=0,recovered=0;
 function record(r){
   if(observed.has(r.key)&&observed.get(r.key)!==r.price){
     conflicts.add(r.key);rows.delete(r.key);
   }
   observed.set(r.key,r.price);
 }
 async function scan(){
  pages++;
  const a=await sweep(false), b=await sweep(true);
  const merge=(f,r)=>{
    for(const [k,v] of f){
      if(k>=start&&k<=end&&r.get(k)?.price===v.price&&!conflicts.has(k))rows.set(k,v);
    }
  };
  if(new Set([...a.keys(),...b.keys()]).size<Math.min(2,dates.length))throw Error('양방향 일치 일정 부족');
  merge(a,b);
  const positions=new Map();
  for(const [k,v] of [...a,...b]){
    if(!positions.has(k))positions.set(k,[]);
    positions.get(k).push(v.x);
  }
  const ks=[...positions.keys()].sort((x,y)=>x-y);
  if(ks.length>=2){
   const lo=ks[0],hi=ks.at(-1);
   const gaps=dates.filter(k=>!rows.has(k)&&!conflicts.has(k)&&k>=lo-day&&k<=hi+day);
   if(gaps.length){
    const {left,right}=locate();
    const points=new Set();
    for(const k of gaps){
     const before=ks.filter(v=>v<k).at(-1),after=ks.find(v=>v>k);
     const x1=before==null?left:Math.max(left,Math.min(...positions.get(before))-5);
     const x2=after==null?right-1:Math.min(right-1,Math.max(...positions.get(after))+5);
     for(let x=x1;x<=x2;x+=2)points.add(x);
    }
    if(points.size){
     repairs++;
     const xs=[...points].sort((x,y)=>x-y);
     const f=await sweep(false,xs),r=await sweep(true,xs);
     merge(f,r);
     recovered+=gaps.filter(k=>rows.has(k)).length;
     for(const [k,v] of f)if(v.price===r.get(k)?.price&&!conflicts.has(k)){a.set(k,v);b.set(k,v)}
    }
   }
  }
  const keys=[...a.keys()].filter(k=>a.get(k).price===b.get(k)?.price&&!conflicts.has(k));
  if(keys.length<Math.min(2,dates.length))throw Error('양방향 일치 일정 부족');
  return [Math.min(...keys),Math.max(...keys)];
 }
 try{
  let range=await scan();
  for(const dir of [-1,1]){
   for(let i=0;i<4&&pages<7&&rows.size<dates.length;i++){
    if(dir<0?range[0]<=start:range[1]>=end)break;
    await clearGraphAd();
    const button=arrow(dir);
    if(!button){reason+=' '+(dir<0?'이전':'다음')+' 버튼 미확인.';break;}
    const old=range;
    button.click();
    await pause(1100);
    range=await scan();
    if(dir<0?range[0]>=old[0]:range[1]<=old[1]){
      reason+=' 날짜 이동 미확인.';break;
    }
   }
  }
 }catch(e){reason+=' '+(e instanceof Error&&e.name==='Error'?e.message:'화면 판독 중단');}
 if(!box.isConnected)return;
 const missing=dates.filter(k=>!rows.has(k)).map(k=>monthDay(new Date(k)));
 return {values:[...rows.values()].map(r=>[new Date(r.key).toISOString().slice(0,10),r.price]),midAds,top:[...rows.values()].sort((a,b)=>a.price-b.price||a.key-b.key).slice(0,3),count:rows.size,total:dates.length,pages,conflicts:conflicts.size,reason:reason.trim(),missing,repairs,recovered};
},expected);
 ensure(!stop&&result);
 log('광고 닫힘 확인 · 준비 '+closedAds+'회 · 판독 중 '+result.midAds+'회');
 if(!await checked()||await spin.getAttribute('aria-valuenow')!=='4'||!await button(allAirports?group:single).isVisible()||!await button(seoul).isVisible())problem('판독 후 조건 변경');
 log('일치 '+result.count+' / '+result.total+'개 · 검사 '+result.pages+'화면 · 충돌 '+result.conflicts+'개');
 log('부분 재검사 '+result.repairs+'회 · 추가 일치 '+result.recovered+'개');
 if(result.missing.length)log('미확인 출발일 '+result.missing.join(', '));
 if(result.reason)problem('판독 상태 · '+result.reason.replace(/[^가-힣0-9 ]/g,'').slice(0,100));
 if(!result.count)problem('일치한 일정 없음');
 const partial=result.count!==result.total||result.conflicts>0;
 log((partial?'일부 일정만 확인 · 전체 최저가 미확정':'전체 일정 확인')+' · 그래프 참고가 · 예약 및 결제 조건 미검증');
 for(const row of result.top) log('왕복 참고가 '+row.label+' '+row.price.toLocaleString('ko-KR')+'원');
 await guard();
 ensure(!stop&&result.values.length===result.count);
 require('fs').writeFileSync('quotes.json',JSON.stringify({area:allAirports?'SPK':'CTS',rows:result.values,total:result.total,requests:hits,observed:Date.now()}),{flag:'wx'});
 if(partial)log('부분 판독 완료');
 if(!partial)step('그래프 참고가 전 일정 판독 완료');}finally{checkpoint('그래프 검사 종료')}
}
run().catch(e=>{log('중단 · '+(stop||stage+' · '+diagnostic(e)));process.exitCode=1}).finally(async()=>{
 log('그래프 화면 요청 '+hits+'건 · 도구가 제한한 요청 '+blocked+'건');
 if(browser)await browser.close();
});