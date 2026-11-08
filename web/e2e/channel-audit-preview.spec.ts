import { expect, test } from "@playwright/test";

const apiKey = process.env.E2E_API_KEY ?? "";

test("manual video details show the returned review", async ({ page }) => {
  test.skip(!apiKey, "Set E2E_API_KEY for the local preview");
  await page.route("**/api/channel-audits/preview", async (route) => {
    expect(route.request().postDataJSON()).toEqual({
      videos: [{ video_id: "abc123_-XYZ", title: "Test title", description: "" }],
    });
    await route.fulfill({ json: [
      { video_id: "abc123_-XYZ", field: "title", state: "present" },
      { video_id: "abc123_-XYZ", field: "description", state: "missing" },
      { video_id: "abc123_-XYZ", field: "tags", state: "unknown" },
      { video_id: "abc123_-XYZ", field: "end_screen", state: "unknown" },
    ] });
  });
  await page.goto("/login");
  await page.getByLabel("API key").fill(apiKey);
  await page.getByRole("button", { name: "Log in" }).click();
  await page.waitForURL((url) => url.pathname === "/");
  await page.goto("/channel-audit");
  await page.getByLabel("Video ID").fill("abc123_-XYZ");
  await page.getByLabel("Title", { exact: true }).fill("Test title");
  await page.getByRole("button", { name: "Review details" }).click();
  const rows = page.getByRole("region", { name: "Review" }).getByRole("listitem");
  await expect(rows).toHaveCount(4);
  await expect(rows.nth(0)).toContainText("Present");
  await expect(rows.nth(1)).toContainText("Missing");
  await expect(rows.nth(2)).toContainText("Unknown");
});
