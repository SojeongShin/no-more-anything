const $ = (id) => document.getElementById(id);
const HABITS = ['"아무거나"라면서 다 싫다는 애', "무조건 자기 동네로 부르는 애", "맛집에 집착하는 애",
  '"좋아, 근데…"만 하는 애', "늘 30분 늦는 애", "사진이 제일 중요한 애"];
const LENGTHS = { "가볍게 3시간": "가볍게", "저녁까지 5시간": "저녁까지", "한잔까지 6시간": "한잔까지" };
const HABIT_FACES = ["🙄", "🏠", "🍜", "🤔", "⏰", "📸"];
const TONES = { 순한맛: "🌱", 중간맛: "🌶️", 매운맛: "🔥" };
const OWN = "직접 쓰기";
const EXAMPLES = [
  { name: "민지", home: "홍대", mbti: "ENFP", habit: HABITS[2], craving: "마라탕" },
  { name: "준호", home: "판교", mbti: "ISTJ", habit: HABITS[1], craving: "" },
  { name: "서연", home: "잠실", mbti: "INFP", habit: HABITS[0], craving: "" },
];
let meeting = null;
let result = null;
const calm = matchMedia("(prefers-reduced-motion: reduce)");
const wait = (ms) => new Promise((done) => setTimeout(done, ms));

function el(tag, props = {}, ...children) {
  const { style, ...rest } = props;
  const node = Object.assign(document.createElement(tag), rest);
  if (style) node.style.cssText = style;
  node.append(...children);
  return node;
}

const won = (n) => (n ? `약 ${n.toLocaleString("ko-KR")}원` : "무료");
const faceOf = (name) => HABIT_FACES[HABITS.indexOf(meeting.friends.find((f) => f.name === name)?.habit)] ?? "😎";
const color = (name) => `--c: var(--f${meeting.friends.findIndex((f) => f.name === name)})`;

/* 입력 화면 */
function chips(name, options, checked, target = el("div"), emoji = {}) {
  target.className = "chips";
  for (const value of options) {
    target.append(el("label", {}, el("input", { type: "radio", name, value, checked: value === checked }), el("span", {}, emoji[value] ? `${emoji[value]} ${value}` : value)));
  }
  return target;
}

function field(label, className, props) {
  return el("label", {}, label, el("input", { className, ...props }));
}

function friendCard(example, i) {
  const own = el("input", { className: "own", maxLength: 60, hidden: true, placeholder: "예: 메뉴판을 20분 보는 애" });
  own.setAttribute("aria-label", "직접 쓰는 스타일");
  const habits = chips(`habit${i}`, [...HABITS, OWN], example.habit, undefined, Object.fromEntries(HABITS.map((h, k) => [h, HABIT_FACES[k]])));
  habits.addEventListener("change", (e) => {
    own.hidden = e.target.value !== OWN;
    own.required = !own.hidden;
    if (!own.hidden) own.focus();
  });
  const mbti = el("div", { className: "mbti" });
  ["EI", "SN", "TF", "JP"].forEach((pair, k) => mbti.append(chips(`mbti${i}${k}`, [...pair], example.mbti[k])));
  return el("div", { className: "friend", style: `--c: var(--f${i})` },
    el("div", { className: "pair" },
      field("이름", "name", { value: example.name, maxLength: 10, required: true }),
      field("출발 동네", "home", { value: example.home, maxLength: 30, required: true })),
    el("fieldset", {}, el("legend", {}, "MBTI"), mbti),
    el("fieldset", {}, el("legend", {}, "약속 잡을 때 스타일"), habits, own),
    field("땡기는 음식 (선택)", "craving", { value: example.craving, maxLength: 30, placeholder: "예: 소금빵, 와인" }));
}

function readForm() {
  const picked = (name) => document.querySelector(`input[name="${name}"]:checked`).value;
  return {
    when: $("when").value,
    budget: Number($("budget").value),
    length: LENGTHS[picked("length")],
    tone: picked("tone"),
    friends: [...document.querySelectorAll(".friend")].map((card, i) => {
      const text = (c) => card.querySelector(`.${c}`).value.trim();
      const habit = picked(`habit${i}`);
      return { name: text("name"), home: text("home"), mbti: [0, 1, 2, 3].map((k) => picked(`mbti${i}${k}`)).join(""),
        habit: habit === OWN ? text("own") : habit, craving: text("craving") };
    }),
  };
}

/* 토론 화면 */
function setStatus(name, text) {
  const row = [...$("status").children].find((p) => p.dataset.name === name);
  if (!row) return;
  row.lastChild.textContent = text;
  row.lastChild.className = text.endsWith("끝") ? "" : "doing";
}

function resetStatus(text) {
  $("status").replaceChildren(...meeting.friends.map((f) => {
    const p = el("p", { style: color(f.name) }, `${faceOf(f.name)} `, el("b", {}, f.name), " ", el("span", { className: "doing" }, text));
    p.dataset.name = f.name;
    return p;
  }));
}

function message(name, extra, line, className = "") {
  return el("div", { className: `msg ${className}`, style: color(name) },
    el("div", { className: "face", ariaHidden: "true" }, faceOf(name)),
    el("div", { className: "who" }, name, el("span", {}, extra)),
    el("p", { className: "bubble" }, line));
}

/* 토론을 따라 보고 있을 때만 새 말풍선으로 화면을 내린다 */
function say(...nodes) {
  const following = $("status").getBoundingClientRect().top < innerHeight + 80;
  $("chat").append(...nodes);
  if (following) $("status").scrollIntoView({ block: "end", behavior: calm.matches ? "auto" : "smooth" });
}

function flinch(name) {
  const face = [...$("chat").querySelectorAll(".msg:not(.rebut)")].find((m) => m.dataset.name === name)?.querySelector(".face");
  if (!face) return;
  face.classList.remove("hit");
  void face.offsetWidth; // 연달아 맞아도 모션이 다시 시작되게 한다
  face.classList.add("hit");
}

const handlers = {
  weather({ rows }) {
    if (rows.length) $("topic").textContent += ` 그날 날씨는 ${rows[0].날씨}, ${Math.round(rows[0].기온)}도예요.`;
    resetStatus("장소를 고르는 중");
  },
  search({ friend, area, keyword }) { setStatus(friend, `${area} ${keyword} 찾는 중`); },
  claim(c) {
    if (!$("chat").children.length) $("chat").append(el("h3", { className: "round" }, "1라운드, 주장"));
    const node = message(c.friend, "", c.claim);
    node.append(el("p", { className: "brief" }, el("b", {}, c.area), ` ${c.stops.map((s) => s.name).join(", ")}. ${won(c.cost)}`));
    node.dataset.name = c.friend;
    say(node);
    setStatus(c.friend, "주장 끝");
    if ($("chat").querySelectorAll(".msg").length === 3) resetStatus("반박을 준비하는 중");
  },
  draft({ friend }) { setStatus(friend, "반박 다듬는 중"); },
  rebuttal(r) {
    if (!$("chat").querySelector(".rebut")) $("chat").append(el("h3", { className: "round" }, "2라운드, 반박"));
    say(message(r.friend, ` ${r.target}에게 ${TONES[meeting.tone]}`, r.line, "rebut"));
    flinch(r.target);
    setStatus(r.friend, "반박 끝");
    if ($("chat").querySelectorAll(".rebut").length === 3) $("status").replaceChildren(el("p", {}, "⚖️ ", el("span", { className: "doing" }, "진행자가 점수를 매기는 중")));
  },
  result(r) { result = r; showVerdict(); },
  error({ message: text }) { showError(text); },
};

function showError(text) {
  $("status").replaceChildren();
  $("error").textContent = text;
  $("error").hidden = false;
}

/* 판결 화면 */
function courseBody(r) {
  const stops = el("ol", { className: "stops" });
  for (const s of r.stops) {
    const mapLink = (label, href) => {
      const a = el("a", { href, target: "_blank", rel: "noopener" }, label);
      a.setAttribute("aria-label", `${s.name} ${label}에서 보기`);
      return a;
    };
    // 장소는 카카오에서 찾았으므로 네이버에는 없거나 이름이 다를 수 있다.
    const links = el("div", { className: "maps" },
      mapLink("카카오맵", s.url.replace("http://", "https://")),
      mapLink("네이버 지도", `https://map.naver.com/p/search/${encodeURIComponent(`${s.name} ${s.address}`)}`));
    stops.append(el("li", {}, el("time", {}, s.at), el("div", {}, s.name, el("small", {}, `${s.category.split(" > ").pop()}, ${s.minutes}분, ${won(s.cost)}${s.walk ? `, 앞 장소에서 걸어서 ${s.walk}분` : ""}`)), links));
  }
  const scores = el("dl", { className: "scores" });
  for (const [name, weight] of Object.entries(result.weights)) {
    scores.append(el("dt", {}, name, " ", el("span", {}, `${weight}%`)),
      el("div", { className: "track", ariaHidden: "true" }, el("i", { style: `width: ${r.points[name] * 10}%` })),
      el("dd", {}, `${r.points[name]}점`));
  }
  const km = Object.entries(r.travel_km).map(([n, d]) => `${n} ${d}km`).join(", ");
  return [el("p", { className: "reason" }, r.reason), stops, scores, el("p", { className: "km" }, `출발지에서 직선거리: ${km}`)];
}

function showVerdict() {
  $("status").replaceChildren();
  const [first, ...rest] = result.ranking;
  $("ranking").replaceChildren(
    el("article", { className: "first", style: color(first.friend) },
      el("h3", {}, "👑 ", `1위 ${first.area}`),
      el("p", { className: "by" }, `${first.friend}의 제안, 총점 ${first.total}점, 1인 ${won(first.cost)}`), ...courseBody(first)),
    ...rest.map((r) => el("details", { className: "rest", style: color(r.friend) },
      el("summary", {}, `${r.rank}위 ${r.area}, ${r.friend}의 제안, ${r.total}점`), el("div", { className: "body" }, ...courseBody(r)))));
  $("verdict").hidden = false;
  if (!calm.matches) $("verdict").scrollIntoView({ behavior: "smooth" });
}

function shareText() {
  const day = new Date(meeting.when).toLocaleString("ko-KR", { month: "long", day: "numeric", weekday: "short", hour: "numeric", minute: "2-digit" });
  const [first, ...rest] = result.ranking;
  return [`[아무거나 금지] ${day}`, `1위 ${first.area} (${first.friend}의 제안)`,
    ...first.stops.map((s) => `${s.at} ${s.name} (${s.address})`), `1인 ${won(first.cost)}`,
    `이유: ${first.reason}`, "", ...rest.map((r) => `${r.rank}위 ${r.area}: ${r.stops.map((s) => s.name).join(", ")}`)].join("\n");
}

async function start(body) {
  const buttons = document.querySelectorAll("button");
  buttons.forEach((b) => (b.disabled = true));
  $("error").hidden = $("verdict").hidden = true;
  $("chat").replaceChildren();
  $("topic").textContent = body.objection ? `이의: ${body.objection}.` : `${body.tone}으로 토론해요. 1~2분 걸려요.`;
  resetStatus("자리에 앉는 중");
  $("debate").hidden = false;
  $("debate").scrollIntoView();
  $("debate").dataset.tone = body.tone;
  let finished = false;
  let turn = Promise.resolve(); // 한 명씩 차례로 말하게 한다
  try {
    const res = await fetch("/api/debate", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    if (!res.ok) throw new Error(res.status);
    const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
    let rest = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      const lines = (rest + value).split("\n");
      rest = lines.pop();
      for (const line of lines) {
        const event = JSON.parse(line);
        finished ||= event.type === "result" || event.type === "error";
        if (event.type === "search") { handlers.search(event); continue; }
        turn = turn.then(async () => {
          handlers[event.type]?.(event);
          if (event.type === "claim" || event.type === "rebuttal") await wait(1100);
        });
      }
    }
    await turn;
    if (!finished) throw new Error("stream ended early");
  } catch (e) {
    console.error(e);
    showError("서버와 연결이 끊겼어요. 다시 시작해 주세요.");
  }
  buttons.forEach((b) => (b.disabled = false));
}

/* 시작 */
chips("length", Object.keys(LENGTHS), "한잔까지 6시간", $("length"));
chips("tone", Object.keys(TONES), "매운맛", $("tone"), TONES);
$("friends").append(...EXAMPLES.map(friendCard));
const next = new Date();
next.setDate(next.getDate() + ((6 - next.getDay() + 7) % 7 || 7)); // 다가오는 토요일
const pad = (n) => String(n).padStart(2, "0");
$("when").value = `${next.getFullYear()}-${pad(next.getMonth() + 1)}-${pad(next.getDate())}T15:00`;

$("form").addEventListener("submit", (e) => {
  e.preventDefault();
  meeting = readForm();
  start(meeting);
});

$("objection").addEventListener("submit", (e) => {
  e.preventDefault();
  const previous = result.ranking.map((r) => `${r.rank}위 ${r.friend}안(${r.area}): ${r.stops.map((s) => s.name).join(" > ")}`).join("; ");
  start({ ...meeting, objection: $("objectionText").value.trim(), previous: previous.slice(0, 600) });
  $("objectionText").value = "";
});

$("copy").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(shareText());
    $("copy").textContent = "결과를 복사했어요";
  } catch {
    $("copy").textContent = "복사하지 못했어요";
  }
  setTimeout(() => ($("copy").textContent = "결과 복사하기"), 2000);
});
