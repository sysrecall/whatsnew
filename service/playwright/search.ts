import { chromium, devices } from 'playwright';
import type { Browser, Page } from 'playwright';

async function captchaPresent(page: Page) {
  const selectors = [
    'iframe[src*="recaptcha"]',
    'iframe[title*="reCAPTCHA" i]',
    '#captcha',
    '[id*="captcha" i]',
    '[class*="captcha" i]',
    'text="reCAPTCHA"',
    'text="Verify you are human"',
  ];

  for (const selector of selectors) {
    try {
      const locator = page.locator(selector);
      
      if (await locator.count() > 0) {
        return true;
      }
    } catch { }
  }
  
  return false;
}

async function resultsPresent(page: Page): Promise<boolean> {
  const results = page.locator("h3");

  try {
    return await results
      .first()
      .isVisible({ timeout: 500 });
  } catch {
    return false;
  }
}

async function waitForCaptcha(page: Page): Promise<void> {
  if (await resultsPresent(page)) {
    return;
  }

  if (!captchaPresent(page)) {
    return;
  }
  
  console.log("Captcha Detected");
  console.log("Complete captcha manually in the browser to proceed...");

  while (true) {
    if (await resultsPresent(page)) {
      break;
    }

    if (!captchaPresent(page)) {
      await page.waitForTimeout(1000);

      if (await resultsPresent(page)) {
        break;
      }
    }

    await page.waitForTimeout(1000);
  }

  console.log("Captcha Complete!");
}

type SearchResult = {
  title: string;
  url: string;
};

async function scrapeResultPage(page: Page): Promise<SearchResult[]> {
  return page.locator("h3").evaluateAll((headings) => {
    const results: SearchResult[] = [];
    
    for (const h3 of headings) {
      const title = h3.textContent?.trim() ?? "";

      const anchor = h3.closest("a");
      const url = anchor?.href ?? "";

      if (title && url) {
        results.push({
          title,
          url
        });
      }
    }

    return results;
  })
} 

export async function scrapeGoogle(
  browser: Browser,
  query: string,
  maxPages: number = 20
) : Promise<SearchResult[]> {

  const device = devices['Desktop Chrome'];
  const context = await browser.newContext(device);

  const page = await context.newPage();

  const results: SearchResult[] = [];

  try {
    await page.goto("https://www.google.com", {
      waitUntil: "domcontentloaded"
    });

    const search = page.locator("textarea[name=q]");
    await search.fill(query);
    await search.press("Enter");
    
    await page.waitForLoadState("domcontentloaded");

    for (let pageNumber = 1; pageNumber <= maxPages; pageNumber++) {
      console.log(`Scraping page ${pageNumber}...`);

      try {
        await page.locator("h3").first().waitFor({
          state: "visible",
          timeout: 3_000,
        })
      } catch {

      }
      
      await waitForCaptcha(page);

      const pageResults = await scrapeResultPage(page);

      console.log(`Found ${pageResults.length} results`);

      results.push(...pageResults);

      // find next button

      const nextButton = page.locator(
        'a#pnnext, a[aria-label="Next"], a[aria-label*="Next"]'
      ).first();

      if (await nextButton.count() === 0) {
        console.log('Search Exhausted.');
        break;
      }

      // go to next page
      await nextButton.click();
      await page.waitForLoadState('domcontentloaded');

      await page.waitForTimeout(1000);
    }
    
  } finally {
    await context.close();
  }

  return results;
}