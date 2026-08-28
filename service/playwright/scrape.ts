import { devices, type Browser } from "playwright";

export async function scrapeLink(
  browser: Browser,
  url: string
) : Promise<string> {

  const device = devices['Desktop Chrome'];
  const context = await browser.newContext(device);

  const page = await context.newPage();

  try {
    await page.goto(url, {
      waitUntil: "domcontentloaded"
    });

    return await page.locator('body').innerText();
    
  } finally {
    await context.close();
  }
}