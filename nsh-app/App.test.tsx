import { expect, open, test } from "nsh/test";

test("Desktop 1180x760: renders pool, switches all 4 native tabs and toggles quick key form", async () => {
  const app = await open("./App.tsx", {
    width: 1180,
    height: 760,
  });

  await new Promise((r) => setTimeout(r, 250));
  const texts = app.texts();
  expect(texts).toContain("算力泉 TokenSpring");
  expect(texts).toContain("本地免费算力池");
  expect(texts).toContain("+ 快速粘 Key 入池");

  // Toggle inline quick key form
  await app.press("+ 快速粘 Key 入池");
  await new Promise((r) => setTimeout(r, 150));
  expect(app.texts()).toContain("确认测速并入池");

  // Switch to Free Models tab
  await app.press("免费模型");
  await new Promise((r) => setTimeout(r, 150));
  expect(app.texts()).toContain("免费模型全景图鉴");
  expect(app.texts()).toContain("S 级旗舰");

  // Switch to Live Chat tab and select auto:strong route
  await app.press("极速试调");
  await new Promise((r) => setTimeout(r, 150));
  expect(app.texts()).toContain("多通道极速试调台");
  await app.press("text:auto:strong");
  await new Promise((r) => setTimeout(r, 100));
  expect(app.texts().some((t) => t.includes("当前路由：auto:strong"))).toBe(true);

  // Switch to Savings & Settings tab
  await app.press("战报与设置");
  await new Promise((r) => setTimeout(r, 150));
  expect(app.texts()).toContain("省钱战报与原生设置");
  expect(app.texts()).toContain("复制中文战报（小红书/即刻）");
});

test("Compact 390x844: renders bottom tabs and switches cleanly", async () => {
  const app = await open("./App.tsx", {
    width: 390,
    height: 844,
  });

  await new Promise((r) => setTimeout(r, 200));
  expect(app.texts()).toContain("本地免费算力池");
  expect(app.texts()).toContain("模型");
  expect(app.texts()).toContain("试调");
  expect(app.texts()).toContain("战报");

  await app.press("战报");
  await new Promise((r) => setTimeout(r, 150));
  expect(app.texts()).toContain("省钱战报与原生设置");
});
