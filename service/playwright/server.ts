import Fastify from 'fastify';
import PQueue from 'p-queue';
import { chromium } from 'playwright';
import type { Browser } from 'playwright';
import { scrapeGoogle } from './scrape.ts';

let browser: Browser;

const queue = new PQueue({ concurrency: 1 });
const app = Fastify();

app.post<{ Body: { queries: string[]; maxPages?: number } }>('/scrape', async (req) => {
  const { queries, maxPages = 3 } = req.body;

  const jobs = queries.map((q) => 
    queue.add(() => scrapeGoogle(browser, q, maxPages))
  );

  const results = await Promise.all(jobs);

  return { results: queries.map((q, i) => ({ query: q, results: results[i] })) };
});

app.listen({ port: 3465 }, async () => {
  browser = await chromium.launch({ headless: false });
  console.log("Scraper service ready on :3465");
})

process.on('SIGTERM', async () => {
  console.log('Bye!')
  await browser.close();
  process.exit(0);
})
