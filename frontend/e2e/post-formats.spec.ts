/**
 * Post formats in Post Studio: an Instagram carousel, Reel and Story, Facebook photos and video, what the
 * reviewer and the client see, and approval being tied to the order.
 */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

import { expectNoSideways, newAccount, newBrandAndPost, open, signIn, watchErrors, type Account } from "./helpers";

const box = (kind: string, ...body: Buffer[]) => {
  const content = Buffer.concat(body);
  const head = Buffer.alloc(8);
  head.writeUInt32BE(content.length + 8);
  head.write(kind, 4, "latin1");
  return Buffer.concat([head, content]);
};
const words = (...n: number[]) => {
  const b = Buffer.alloc(n.length * 4);
  n.forEach((v, i) => b.writeUInt32BE(v, i * 4));
  return b;
};
/** An MP4 with a real header (length, 1080 x 1920) and no pictures: enough for every rule we check. */
const mp4 = (seconds: number) =>
  Buffer.concat([
    box("ftyp", Buffer.from("isom\0\0\0\0isommp42", "latin1")),
    box(
      "moov",
      box("mvhd", words(0, 0, 0, 1000, seconds * 1000), Buffer.alloc(80)),
      box("trak", box("tkhd", Buffer.alloc(40), words(0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000), words(1080 << 16, 1920 << 16))),
    ),
    box("mdat", Buffer.alloc(64)),
  ]);

/** Plain pictures in different colours, drawn by the browser. */
async function pictures(page: Page, colours: string[], width = 800, height = 1000): Promise<Buffer[]> {
  const urls = await page.evaluate(
    ([list, w, h]) =>
      (list as string[]).map((c) => {
        const canvas = Object.assign(document.createElement("canvas"), { width: w, height: h });
        const g = canvas.getContext("2d")!;
        g.fillStyle = c;
        g.fillRect(0, 0, w as number, h as number);
        return canvas.toDataURL("image/jpeg").split(",")[1]!;
      }),
    [colours, width, height] as const,
  );
  return urls.map((u) => Buffer.from(u, "base64"));
}

async function upload(request: APIRequestContext, a: Account, postId: string, name: string, mimeType: string, buffer: Buffer) {
  const r = await request.post("/api/v1/media/upload", {
    headers: { Authorization: `Bearer ${a.token}` },
    multipart: { post_id: postId, file: { name, mimeType, buffer } },
  });
  expect(r.status(), await r.text()).toBe(201);
}

const formatOf = async (request: APIRequestContext, a: Account, postId: string) => {
  const r = await request.get(`/api/v1/posts/${postId}`, { headers: { Authorization: `Bearer ${a.token}` } });
  return (await r.json()).platform_targets?.instagram?.format ?? "feed";
};

test("carousel: swipe preview, cover, and moving a photo needs approval again", async ({ page, request }) => {
  const errors = watchErrors(page);
  const account = await newAccount(request);
  const { postId } = await newBrandAndPost(request, account);
  await signIn(page, account);
  for (const [i, jpg] of (await pictures(page, ["#c2410c", "#15803d", "#1d4ed8"])).entries())
    await upload(request, account, postId, `p${i}.jpg`, "image/jpeg", jpg);

  await open(page, `/posts/${postId}`);
  await expect(page.getByText("1 · Cover")).toBeVisible();
  const preview = page.getByRole("article", { name: "Instagram post preview" });
  await expect(preview.getByText("1/3")).toBeVisible();
  await preview.getByRole("button", { name: "Next item" }).click();
  await expect(preview.getByText("2/3")).toBeVisible();
  // Every picture really arrives (not a black box or "couldn't load").
  await expect.poll(() => preview.locator("img").evaluateAll((all) => all.map((i) => (i as HTMLImageElement).naturalWidth))).toEqual([800, 800, 800]);
  await expectNoSideways(page, "the carousel editor");
  await page.screenshot({ path: test.info().outputPath("carousel.png"), fullPage: true });

  const headers = { Authorization: `Bearer ${account.token}` };
  for (const step of ["submit", "approve"]) expect((await request.post(`/api/v1/posts/${postId}/${step}`, { headers })).status()).toBe(200);
  await page.reload();
  await page.getByRole("button", { name: "Move later" }).first().click();
  const ask = page.getByRole("alertdialog");
  await expect(ask.getByText("Change the order and send back for approval?")).toBeVisible();
  await ask.getByRole("button", { name: "Change anyway" }).click();
  await expect(page.getByText("Order changed. It needs approval again.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Send for approval" }).first()).toBeVisible();
  expect(errors).toEqual([]);
});

test("reel: suggested for a single video, saved, and named for the reviewer", async ({ page, request }) => {
  const errors = watchErrors(page);
  const account = await newAccount(request);
  const { postId } = await newBrandAndPost(request, account);
  await upload(request, account, postId, "clip.mp4", "video/mp4", mp4(12));
  await signIn(page, account);
  await open(page, `/posts/${postId}`);

  await expect(page.getByText("0:12")).toBeVisible();
  await expect(page.getByText("Instagram posts a single video as a Reel.")).toBeVisible();
  await page.getByRole("button", { name: "Switch to Reel" }).click();
  await expect(page.getByRole("radio", { name: /Reel/ })).toBeChecked();
  await expect(page.getByText("Instagram posts a single video as a Reel.")).toBeHidden();
  const reel = page.getByRole("article", { name: "Instagram Reel preview" });
  await expect(reel.getByText("Fresh croissants")).toBeVisible();
  await expect.poll(() => formatOf(request, account, postId)).toBe("reel");
  await expectNoSideways(page, "the Reel editor");
  await page.screenshot({ path: test.info().outputPath("reel.png"), fullPage: true });

  // The words of the channel are still the shared ones: choosing a format isn't own text.
  await page.getByRole("button", { name: /Instagram/, pressed: false }).first().click();
  await expect(page.getByRole("switch", { name: "Use different text for Instagram" })).not.toBeChecked();

  await request.post(`/api/v1/posts/${postId}/submit`, { headers: { Authorization: `Bearer ${account.token}` } });
  await page.reload();
  await expect(page.getByRole("heading", { name: "Caption on Instagram Reel" })).toBeVisible();
  await expect(page.getByText("1 video", { exact: true })).toBeVisible();
  expect(errors).toEqual([]);
});

test("story: no caption, one file only, and accessible", async ({ page, request }) => {
  const errors = watchErrors(page);
  const account = await newAccount(request);
  const { postId } = await newBrandAndPost(request, account);
  await signIn(page, account);
  const [a, b] = await pictures(page, ["#be185d", "#0f766e"], 720, 1280);
  await upload(request, account, postId, "a.jpg", "image/jpeg", a!);

  await open(page, `/posts/${postId}`);
  await expect(page.getByText(/too tall for a post/)).toBeVisible();
  await page.getByRole("radio", { name: /Story/ }).check();
  const story = page.getByRole("article", { name: "Instagram Story preview" });
  await expect(story).toBeVisible();
  await expect(story.getByText("Fresh croissants")).toHaveCount(0);
  await expect(page.getByText("No caption", { exact: true })).toBeVisible();
  await expect.poll(() => formatOf(request, account, postId)).toBe("story");
  await expectNoSideways(page, "the Story editor");
  await page.screenshot({ path: test.info().outputPath("story.png"), fullPage: true });
  const scan = await new AxeBuilder({ page }).include("#ig-format").include('[aria-label="Instagram Story preview"]').analyze();
  expect(scan.violations.map((v) => `${v.id}: ${v.help}`)).toEqual([]);

  await upload(request, account, postId, "b.jpg", "image/jpeg", b!);
  await page.reload();
  await expect(page.getByText(/A Story is one photo or one video/)).toBeVisible();
  await page.getByRole("button", { name: "Switch to Post" }).click();
  await expect.poll(() => formatOf(request, account, postId)).toBe("feed");
  expect(errors).toEqual([]);
});

test("facebook: a photo grid, one video, but never both", async ({ page, request }) => {
  const errors = watchErrors(page);
  const account = await newAccount(request);
  const { postId } = await newBrandAndPost(request, account);
  await signIn(page, account);
  for (const [i, jpg] of (await pictures(page, ["#c2410c", "#15803d", "#1d4ed8", "#a16207", "#7e22ce", "#0f766e"])).entries())
    await upload(request, account, postId, `p${i}.jpg`, "image/jpeg", jpg);

  await open(page, `/posts/${postId}`);
  await page.getByRole("tab", { name: "Facebook" }).click();
  const grid = page.getByRole("group", { name: "6 photos" });
  await expect(grid.locator("img")).toHaveCount(5);
  await expect(grid.getByText("+1")).toBeVisible();
  await expect.poll(() => grid.locator("img").evaluateAll((all) => all.every((i) => (i as HTMLImageElement).naturalWidth > 0))).toBe(true);
  await expectNoSideways(page, "the Facebook preview");
  await page.getByRole("article", { name: "Facebook post preview" }).screenshot({ path: test.info().outputPath("facebook.png") });

  await upload(request, account, postId, "clip.mp4", "video/mp4", mp4(12));
  await page.reload();
  await page.getByRole("tab", { name: "Facebook" }).click();
  await expect(page.getByText(/photos or one video in a post, not both/)).toBeVisible();
  await expect(page.getByText("Check media")).toBeVisible();

  const second = await newBrandAndPost(request, account);
  await upload(request, account, second.postId, "clip.mp4", "video/mp4", mp4(12));
  await open(page, `/posts/${second.postId}`);
  await page.getByRole("tab", { name: "Facebook" }).click();
  await expect(page.getByRole("article", { name: "Facebook post preview" }).locator("video")).toBeVisible();
  expect(errors).toEqual([]);
});
