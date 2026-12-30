// 설정 화면: 저장은 IPC 없이 https://pai-setup.invalid/save 로 폼 제출 → 앱(Rust)이 가로채 검증·저장한다.
// 앱은 오류를 #error=... 로 돌려준다(해시만 바뀌므로 hashchange에서 다시 그린다).
const $ = (id) => document.getElementById(id);
function render(first) {
  const params = new URLSearchParams(location.hash.slice(1));
  if (first === true) {  // 저장된 값은 처음에만 채운다(오류 후에는 입력한 값을 유지)
    $("server").value = params.get("server") || "";
    if (params.get("login")) { $("login").value = params.get("login"); document.querySelector("details").open = true; }
  }
  const err = params.get("error");
  $("error").textContent = err || ""; $("error").hidden = !err;
  $("server").focus();
}
window.addEventListener("hashchange", render);
render(true);
