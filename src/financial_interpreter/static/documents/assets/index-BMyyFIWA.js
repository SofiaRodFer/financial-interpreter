const __vite__mapDeps=(i,m=__vite__mapDeps,d=(m.f||(m.f=["assets/DocumentsApp-DwzPgrrn.js","assets/theme-BDs3Yqo4.js","assets/AppSidebar-CK7uLpmZ.js","assets/AuthGate-BE1QBDRb.js"])))=>i.map(i=>d[i]);
import{a as e,c as t,i as n,n as r,o as i,r as a,s as o,t as s}from"./theme-BDs3Yqo4.js";(function(){let e=document.createElement(`link`).relList;if(e&&e.supports&&e.supports(`modulepreload`))return;for(let e of document.querySelectorAll(`link[rel="modulepreload"]`))n(e);new MutationObserver(e=>{for(let t of e)if(t.type===`childList`)for(let e of t.addedNodes)e.tagName===`LINK`&&e.rel===`modulepreload`&&n(e)}).observe(document,{childList:!0,subtree:!0});function t(e){let t={};return e.integrity&&(t.integrity=e.integrity),e.referrerPolicy&&(t.referrerPolicy=e.referrerPolicy),t.credentials=e.crossOrigin===`use-credentials`?`include`:e.crossOrigin===`anonymous`?`omit`:`same-origin`,t}function n(e){if(e.ep)return;e.ep=!0;let n=t(e);fetch(e.href,n)}})();var c=t(o(),1),l=i();function u(e){if(!e.startsWith(`/`)||e.startsWith(`//`)||e.includes(`\\`))throw Error(`Caminho da API inválido`);let t=document.querySelector(`meta[name="financial-api-base"]`)?.content;if(!t)return e;let n=new URL(t);if(n.protocol!==`https:`||n.username||n.password||n.pathname!==`/`||n.search||n.hash)throw Error(`Configuração HTTPS da API inválida`);return new URL(e,n).toString()}var d=a(),f=`modulepreload`,p=function(e){return`/static/documents/`+e},m={},h=function(e){return e.pathname.endsWith(`.css`)},g=function(e,t,n){let r=Promise.resolve();if(t&&t.length>0){let e,i=document.querySelector(`meta[property=csp-nonce]`),a=i?.nonce||i?.getAttribute(`nonce`);function o(e){return Promise.all(e.map(e=>Promise.resolve(e).then(e=>({status:`fulfilled`,value:e}),e=>({status:`rejected`,reason:e}))))}function s(e){return import.meta.resolve?new URL(import.meta.resolve(e)):new URL(e,import.meta.url)}r=o(t.map(t=>{t=p(t,n);let r=s(t);if(r.href in m)return;m[r.href]=!0;let i=h(r);if(e===void 0){e={all:new Set,styles:new Set};let t=document.getElementsByTagName(`link`);for(let n=t.length-1;n>=0;n--){let r=t[n];e.all.add(r.href),r.rel===`stylesheet`&&e.styles.add(r.href)}}if((i?e.styles:e.all).has(r.href))return;let o=document.createElement(`link`);if(o.rel=i?`stylesheet`:f,i||(o.as=`script`),o.crossOrigin=``,o.href=r.href,a&&o.setAttribute(`nonce`,a),document.head.appendChild(o),i)return new Promise((e,t)=>{o.addEventListener(`load`,e),o.addEventListener(`error`,()=>t(Error(`Unable to preload CSS for ${r}`)))})}).filter(e=>e!==void 0))}function i(e){let t=new Event(`vite:preloadError`,{cancelable:!0});if(t.payload=e,window.dispatchEvent(t),!t.defaultPrevented)throw e}return r.then(t=>{for(let e of t||[])e.status===`rejected`&&i(e.reason);return e().catch(i)})},_=(0,c.lazy)(()=>g(()=>import(`./DocumentsApp-DwzPgrrn.js`),__vite__mapDeps([0,1,2]))),v=(0,c.lazy)(()=>g(()=>import(`./AuthGate-BE1QBDRb.js`),__vite__mapDeps([3,1,0,2]))),y=n.main`
  display: grid;
  min-height: 100vh;
  place-items: center;
  padding: 24px;
  color: ${({theme:e})=>e.colors.text};
  background: ${({theme:e})=>e.colors.canvas};
`,b=n.section`
  width: min(460px, 100%);
  padding: clamp(24px, 5vw, 36px);
  border: 1px solid ${({theme:e})=>e.colors.border};
  border-radius: 16px;
  background: ${({theme:e})=>e.colors.surface};
`,x=n.h1`
  margin: 0;
  font-size: 22px;
`,S=n.p`
  margin: 10px 0 0;
  color: ${({theme:e})=>e.colors.textSecondary};
  font-size: 13px;
  line-height: 1.6;
`,C=n.button`
  min-height: 38px;
  margin-top: 16px;
  padding: 0 12px;
  border: 1px solid ${({theme:e})=>e.colors.border};
  border-radius: 8px;
  color: ${({theme:e})=>e.colors.text};
  background: ${({theme:e})=>e.colors.surface};
  font-size: 12px;
  font-weight: 650;
`;function w(){return(0,d.jsx)(y,{"aria-live":`polite`,children:(0,d.jsx)(S,{children:`Verificando a configuração de acesso…`})})}function T(){let[e,t]=(0,c.useState)(null),[n,r]=(0,c.useState)(!1);return(0,c.useEffect)(()=>{let e=!0;return Promise.resolve().then(()=>fetch(u(`/auth/client-config`),{cache:`no-store`})).then(e=>{if(!e.ok)throw Error(`Auth configuration request failed`);return e.json()}).then(n=>{e&&t(n)}).catch(()=>{e&&r(!0)}),()=>{e=!1}},[]),n?(0,d.jsx)(y,{children:(0,d.jsxs)(b,{children:[(0,d.jsx)(x,{children:`Não foi possível conectar`}),(0,d.jsx)(S,{children:`O app não conseguiu conectar ao serviço do Interpretador Financeiro. Verifique sua conexão e tente novamente.`}),(0,d.jsx)(C,{type:`button`,onClick:()=>window.location.reload(),children:`Tentar novamente`})]})}):e?(0,d.jsx)(c.Suspense,{fallback:(0,d.jsx)(w,{}),children:e.required?(0,d.jsx)(v,{config:e}):(0,d.jsx)(_,{})}):(0,d.jsx)(w,{})}var E=document.getElementById(`root`);if(!E)throw Error(`Elemento raiz da interface documental não encontrado`);(0,l.createRoot)(E).render((0,d.jsx)(c.StrictMode,{children:(0,d.jsxs)(e,{theme:r,children:[(0,d.jsx)(s,{}),(0,d.jsx)(T,{})]})}));export{u as t};