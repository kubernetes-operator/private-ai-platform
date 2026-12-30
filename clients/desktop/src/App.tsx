import { useState } from "react";
export default function App() {
  const [query, setQuery] = useState("");
  return <main><h1>Private AI Workspace</h1><p>Air-gap · Gemma 4 E2B · 연결 미구현</p>
    <nav>Chat / Research / Documents / Reports / Settings</nav>
    <label htmlFor="question">질문</label><textarea id="question" value={query} onChange={e => setQuery(e.target.value)} />
    <button disabled>인증 및 연결 후 사용</button><p>이 화면은 개발용 골격입니다.</p></main>;
}
