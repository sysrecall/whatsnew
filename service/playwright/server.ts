import Fastify from 'fastify';
import PQueue from 'p-queue';
import { chromium } from 'playwright';
import type { Browser } from 'playwright';
import { scrapeGoogle as searchGoogle } from './search.ts';
import { scrapeLink } from './scrape.ts';

let browser: Browser;

const queue = new PQueue({ concurrency: 1 });
const app = Fastify();

app.post<{ Body: { queries: string[]; maxPages?: number } }>('/search', async (req) => {
  const { queries, maxPages = 3 } = req.body;

  const jobs = queries.map((q) => 
    queue.add(() => searchGoogle(browser, q, maxPages))
  );

  const results = await Promise.all(jobs);

  return { results: queries.map((q, i) => ({ query: q, results: results[i] })) };
});


app.post<{ Body: { urls: string[] } }>('/scrape', async (req) => {
  const { urls: urls } = req.body;

  const jobs = urls.map((u) => 
    queue.add( () => 
      scrapeLink(browser, u).catch((err) => {
        console.error(`scrape failed for ${u}: ${ err instanceof Error ? err.message : err }`)
        return "";
      })
    )
  );

  const results = await Promise.all(jobs);

  return { results: urls.map((u, i) => ({ url: u, result: results[i] })) };
});

app.listen({ port: 3465 }, async () => {
  // browser = await chromium.launch({ headless: false });
  browser = await chromium.launch();
  console.log("Scraper service ready on :3465");
})

process.on('SIGTERM', async () => {
  console.log('Bye!')
  await browser.close();
  process.exit(0);
})
