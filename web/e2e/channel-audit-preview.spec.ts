import { expect, test } from "@playwright/test";

test("manual video details show the returned review", async ({ page }) => {
  await page.context().addCookies([{ name: "vs_key", value: "synthetic-test-key", url: "http://localhost:3195" }]);
  await page.route("**/api/channel-audits/preview", async (route) => {
    expect(route.request().postDataJSON()).toEqual({
      videos: [{ video_id: "abc123_-XYZ", title: "Test title", description: null }],
    });
    await route.fulfill({ json: [
      { video_id: "abc123_-XYZ", field: "title", state: "present" },
      { video_id: "abc123_-XYZ", field: "description", state: "unknown" },
      { video_id: "abc123_-XYZ", field: "tags", state: "unknown" },
      { video_id: "abc123_-XYZ", field: "end_screen", state: "unknown" },
    ] });
  });
  await page.goto("/channel-audit");
  await page.getByLabel("Video ID").fill("abc123_-XYZ");
  await page.getByLabel("Title", { exact: true }).fill("Test title");
  await page.getByRole("button", { name: "Review details" }).click();
  const rows = page.getByRole("region", { name: "Review" }).getByRole("listitem");
  await expect(rows).toHaveCount(4);
  await expect(rows.nth(0)).toContainText("Present");
  await expect(rows.nth(1)).toContainText("Unknown");
  await expect(rows.nth(2)).toContainText("Unknown");
});
