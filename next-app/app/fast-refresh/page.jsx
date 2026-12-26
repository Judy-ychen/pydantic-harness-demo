"use client";

import { useState } from "react";

export default function RefreshExample() {
  const [draft, setDraft] = useState("");
  const [count, setCount] = useState(0);
  return (
    <main style={{ maxWidth: 640, margin: "10vh auto", padding: 24 }}>
      <a href="/">← 返回茶铺</a>
      <h1>Fast Refresh 验证</h1>
      <p>输入草稿并增加计数。修改本页标题后，检查输入和计数是否保留。</p>
      <label>草稿 <input value={draft} onChange={event => setDraft(event.target.value)} /></label>
      <p>当前计数 <output>{count}</output></p>
      <button onClick={() => setCount(value => value + 1)}>增加 1</button>
    </main>
  );
}
