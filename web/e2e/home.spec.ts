import { expect, test, type Page } from "@playwright/test";

const apiKey = process.env.E2E_API_KEY ?? "";

async function openHome(page: Page, baseURL: string) {
  if (apiKey) {
    await page.goto("/login");
    await page.getByLabel("API key").fill(apiKey);
    await page.getByRole("button", { name: "Log in" }).click();
    await page.waitForURL((url) => url.pathname === "/");
    return;
  }
  await page.context().addCookies([{ name: "vs_key", value: "synthetic-home-key", url: baseURL }]);
  await page.goto("/");
}

test("home page loads with prompt box focused, Make my video disabled when empty, gallery types, and a sentence starts a video", async ({
  page,
  baseURL,
}) => {
  const targetBase = baseURL || "http://localhost:3100";
  let startedSentence = "";

  if (!apiKey) {
    await page.route("**/api/catalog/types", (route) =>
      route.fulfill({
        status: 200,
        json: [
          {
            id: "shorts",
            name: "Short clip",
            description: "Phone-first clips: a few big words at a time, quick cuts.",
            templates: ["karaoke", "bold"],
            default_template: "karaoke",
          },
          {
            id: "explainer",
            name: "Explainer",
            description: "Calm narration with clear captions, for how-tos and lessons.",
            templates: ["calm", "minimal"],
            default_template: "calm",
          },
        ],
      }),
    );
    await page.route("**/api/agent/conversations", (route) =>
      route.fulfill({
        status: 201,
        json: {
          id: "6f1c2b3a-1111-4222-8333-444455556666",
          title: "Why octopuses have three hearts",
          granted_tools: [],
          tool_modes: {},
          approved_tools: [],
          created_at: "2026-11-10T00:00:00Z",
          updated_at: "2026-11-10T00:00:00Z",
        },
      }),
    );
    await page.route("**/api/agent/conversations/6f1c2b3a-1111-4222-8333-444455556666/messages**", async (route) => {
      const body = route.request().postDataJSON() as { text?: string };
      startedSentence = body?.text ?? "";
      await route.fulfill({
        status: 202,
        json: {
          run: {
            id: "22222222-3333-4444-8555-666666666666",
            status: "running",
            stop_reason: null,
            error: null,
            model: "claude-haiku-5-5",
            tool_calls: 0,
            model_calls: 0,
            input_tokens: 0,
            output_tokens: 0,
            cache_write_tokens: 0,
            cache_read_tokens: 0,
            claude_usd: 0,
            claude_unsettled_usd: 0,
            started_at: "2026-11-10T00:00:00Z",
            finished_at: null,
          },
          reply: null,
        },
      });
    });
  }

  await openHome(page, targetBase);

  const promptBox = page.getByTestId("home-prompt");
  const makeButton = page.getByRole("button", { name: "Make my video" });
  const micButton = page.getByTestId("home-mic");

  await expect(promptBox).toBeVisible();
  await expect(promptBox).toBeFocused();
  await expect(micButton).toBeVisible();
  await expect(makeButton).toBeDisabled();

  // Whitespace alone keeps the button disabled.
  await promptBox.fill("   ");
  await expect(makeButton).toBeDisabled();

  // Gallery row shows real video types and never fake sample <video> elements.
  await expect(page.getByTestId("video-type-shorts")).toBeVisible();
  await expect(page.locator("#main video")).toHaveCount(0);

  // Grandparent check: plain words (no job/render/tenant/API key in #main), >=18px body text, big tap targets.
  const mainText = await page.locator("#main").innerText();
  expect(mainText).not.toMatch(/\b(job|jobs|render|rendering|tenant|api key)\b/i);

  const promptFontPx = await promptBox.evaluate((el) => parseFloat(window.getComputedStyle(el).fontSize));
  expect(promptFontPx).toBeGreaterThanOrEqual(18);

  const makeBox = await makeButton.boundingBox();
  const micBox = await micButton.boundingBox();
  expect(makeBox?.height ?? 0).toBeGreaterThanOrEqual(44);
  expect(micBox?.height ?? 0).toBeGreaterThanOrEqual(44);
  expect(micBox?.width ?? 0).toBeGreaterThanOrEqual(44);

  // Typing a sentence enables the button and pressing it starts a video.
  const sentence = `Why octopuses have three hearts ${crypto.randomUUID().slice(0, 8)}`;
  await promptBox.fill(sentence);
  await expect(makeButton).toBeEnabled();
  await makeButton.click();

  await page.waitForURL((url) => url.pathname.startsWith("/agent") || url.pathname.startsWith("/jobs/"));
  if (!apiKey) {
    expect(startedSentence).toContain(sentence);
  }
});

test("home page shows an empty state when no video types are returned and works at phone width", async ({
  page,
  baseURL,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route("**/api/catalog/types", (route) => route.fulfill({ status: 200, json: [] }));

  await openHome(page, baseURL || "http://localhost:3100");

  await expect(page.getByTestId("home-prompt")).toBeVisible();
  await expect(page.getByTestId("catalog-types-empty")).toBeVisible();

  const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
  expect(overflow).toBe(false);
});
