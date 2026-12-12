// The documents host's Lambda@Edge function, on origin response: the documents bucket's answer to a request
// CloudFront's cache couldn't answer, before CloudFront caches it. It does what worker/sites.js serveDocument()
// does for a hostname in FILES_HOSTS: a saved agenda or minutes gets a Link header naming its meeting's page as
// its canonical address, so search engines list the page, with its summary, rather than the PDF. The page comes
// from the same list, files/<host>/<folder>.json in the sites bucket (pipeline/deploy.py), found by the same
// documentPage(). A file of a town's document archive (<prefix>/archive/..., pipeline/document_archive.py) has no
// page, so it's kept out of search engines instead (X-Robots-Tag: noindex): its record is the town's own address
// for it. Everything else is the bucket's answer as it gave it.
//
// The header is cached with the file, so a file's page reaches readers as the cache lets it: the distribution
// keeps a file a day at most, then asks the bucket again, and this function finds its page again.
//
// makeDocumentsHandler({ getObject, host }) takes the sites bucket's reader (getObject(key) is the object's
// body as a string, or null if there is none, and throws if the bucket can't be read; lambda.mjs gives it S3's)
// and the documents' hostname, whose lists it reads.
import { ARCHIVE_PATH, DOCUMENT_PAGE_WAIT_MS, documentPage } from "../sites.js";

export function makeDocumentsHandler({ getObject, host, wait = DOCUMENT_PAGE_WAIT_MS, now = () => Date.now(), log = console.error }) {
  if (!host) throw new Error("the documents' hostname is needed");
  host = host.toLowerCase();
  // documentPage() reads through a Worker's bucket binding: the bucket's reader, in its shape.
  const env = { SITES: { async get(key) {
    const text = await getObject(key);
    return text === null ? null : { json: async () => JSON.parse(text) };
  } } };

  return async function handler(event) {
    const { request, response } = event.Records[0].cf;
    const status = Number(response.status);
    if ((request.method !== "GET" && request.method !== "HEAD") || !((status >= 200 && status < 300) || status === 304)) {
      return response;
    }
    if (ARCHIVE_PATH.test(request.uri)) {
      response.headers["x-robots-tag"] = [{ key: "X-Robots-Tag", value: "noindex" }];
      return response;
    }
    let timer;
    // Finding the page never stops the file being served, nor holds it up for long.
    const page = await Promise.race([
      documentPage(env, host, request.uri, now()).catch((error) => {
        log(`${request.uri}: finding its page failed: ${error.message}`);
        return null;
      }),
      new Promise((resolve) => { timer = setTimeout(() => resolve(null), wait); }),
    ]).finally(() => clearTimeout(timer));
    if (page) response.headers.link = [{ key: "Link", value: `<${page}>; rel="canonical"` }];
    return response;
  };
}
