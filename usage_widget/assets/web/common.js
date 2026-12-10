// 커스텀 모서리 리사이즈 손잡이(그립) 드래그 처리 (common.css의 .resize-grip 참고).
// 테두리가 없는 프레임리스(frameless) 팝업 창은 OS가 기본으로 제공하는 크기 조절
// 테두리가 없다. 그래서 여기 JS에서 드래그한 만큼의 이동량(delta)을 직접 계산해서
// Python 쪽에 window.pywebview.api.resize_by(dw, dh)로 알려주고, 실제 창 크기를
// 늘리거나 줄이는 건 Python이 담당한다 -- 각 팝업의 js_api가 이 호출을
// webui.py에 있는 resize 클로저(closure, 함수가 자기 주변 변수를 계속 기억하는 것.
// 여기서는 "어느 창을 얼마나 조절할지"를 기억하는 함수를 뜻함)로 연결해준다
// (_UsageApi 등 참고).
function initResizeGrip() {
  var grip = document.querySelector(".resize-grip");
  if (!grip) return;

  var startX = 0;
  var startY = 0;

  function onPointerMove(ev) {
    var dw = ev.screenX - startX;
    var dh = ev.screenY - startY;
    startX = ev.screenX;
    startY = ev.screenY;
    window.pywebview.api.resize_by(dw, dh);
  }

  function onPointerUp(ev) {
    grip.releasePointerCapture(ev.pointerId);
    grip.removeEventListener("pointermove", onPointerMove);
    grip.removeEventListener("pointerup", onPointerUp);
  }

  // 일반 마우스 이벤트(mousedown/mousemove/mouseup)가 아니라 굳이 포인터
  // 이벤트(Pointer Events)를 쓰는 이유는, 바로 아래에 나오는
  // setPointerCapture(포인터 캡처, 마우스 버튼을 누른 요소가 커서 위치와
  // 상관없이 계속 이후 이벤트를 받도록 "붙잡아두는" 기능)를 쓰기 위해서다.
  // 이게 없으면, 이 작은 프레임리스 창은 크기가 작다 보니 사용자가 빠르게
  // 드래그할 때 커서가 창 경계를 순식간에 벗어나버릴 수 있는데, 그러면
  // 정작 mouseup 이벤트는 전혀 다른 네이티브(OS) 창/화면 위에서 발생해버려서
  // 이 리스너들한테는 영영 도착하지 않는다. 결과적으로 onPointerMove(당시엔
  // onMouseMove)가 떨어지지 않고 계속 붙어있게 되어서, 나중에 마우스 버튼을
  // 누르지 않은 채로 팝업 위를 지나가기만 해도 계속 resize_by가 호출되는
  // 버그가 있었다.
  grip.addEventListener("pointerdown", function (ev) {
    // stopPropagation만으로는 부족하고 preventDefault를 써야 하는 이유:
    // preventDefault를 호출하면 이 pointerdown 때문에 원래 같이 발생했을
    // "호환용(compatibility)" mousedown 이벤트까지 같이 막아준다. 이
    // mousedown을 창 전체 드래그-이동 리스너(easy_drag)가 감시하고 있어서,
    // 막아두지 않으면 그립을 잡고 크기를 조절하려던 동작이 창을 통째로
    // 옮기는 동작으로 잘못 인식돼버린다.
    ev.preventDefault();
    startX = ev.screenX;
    startY = ev.screenY;
    grip.setPointerCapture(ev.pointerId);
    grip.addEventListener("pointermove", onPointerMove);
    grip.addEventListener("pointerup", onPointerUp);
  });
}

// 설정의 "테마" 값을 이 팝업에 적용한다. "system"이면 data-theme을 아예 떼서
// common.css의 prefers-color-scheme(Windows 앱 모드)를 그대로 따라가게 하고,
// "light"/"dark"면 시스템 설정과 상관없이 그 테마로 고정한다. 설정에서 테마를
// 바꿔 저장하면 Python(webui.py의 _SettingsApi.save)이 이미 열려 있는 다른
// 팝업들에도 window.__applyTheme을 불러줘서, 다시 열지 않아도 바로 바뀐다.
function applyTheme(theme) {
  if (theme === "light" || theme === "dark") {
    document.documentElement.dataset.theme = theme;
  } else {
    delete document.documentElement.dataset.theme;
  }
  // common.css 참고 -- 테마가 정해졌으니 이제 팝업 내용을 보여준다.
  document.documentElement.dataset.themeReady = "1";
}
window.__applyTheme = applyTheme;

// 유리 창(html.glass)의 진하기. 설정의 투명도(40~100%)를 바탕의 불투명도로
// 바꾼다 -- 100%여도 아주 살짝 비치게 두고, 40%면 뒤가 꽤 비친다. 글자는 늘
// 또렷하다. 사용량 팝업과 스플래시가 같이 쓴다.
// low·high는 투명도 40%·100%일 때의 바탕 진하기. 기본값(55~92%)은 바탕 위에 바로
// 글자를 놓는 화면(스플래시)용이다 -- 그보다 옅으면 어두운 화면 위에서 흰 바탕이
// 탁한 회색으로 보였다. 내용이 유리 카드 위에 있는 사용량 팝업은 더 옅게 쓴다.
function applyGlassOpacity(percent, low = 0.55, high = 0.92) {
  const p = Math.min(100, Math.max(40, percent ?? 100));
  const alpha = low + ((p - 40) / 60) * (high - low);
  document.documentElement.style.setProperty("--panel-alpha", alpha.toFixed(3));
}

// 안전장치: 어떤 이유로든 Python 쪽 응답이 늦거나 안 오면(applyTheme이 안
// 불리면) 팝업이 영영 안 보이는 일은 없어야 하므로, 일정 시간 뒤에는 무조건
// 보여준다. 이 경우엔 Windows 앱 모드 기준 색으로 보인다(예전 동작과 같음).
setTimeout(() => {
  document.documentElement.dataset.themeReady = "1";
}, 1500);

// ESC 키로 팝업 닫기. 오른쪽 위 닫기 버튼과 똑같이 그냥 js_api.close()를
// 부르는 것뿐이라, 사용량 팝업의 "핀 고정"(마우스가 벗어나도 안 닫힘) 상태
// 여부와 상관없이 항상 닫힌다 -- 핀 고정은 마우스가 벗어나는 것 같은
// 우발적인 상황에서 안 닫히게 하려고 만든 기능이고, ESC는 사용자가 명확히
// "닫고 싶다"고 누른 것이라 성격이 다르다고 보고 일부러 구분했다. 스플래시
// 화면처럼 close()가 아예 없는 페이지도 이 스크립트를 같이 불러 쓰므로,
// 그런 페이지에서 에러가 나지 않도록 close가 실제로 있는지부터 확인한다.
document.addEventListener("keydown", (ev) => {
  if (ev.key !== "Escape") return;
  if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.close === "function") {
    window.pywebview.api.close();
  }
});
