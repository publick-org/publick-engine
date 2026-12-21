// The documents host's Lambda@Edge function, on origin response: the documents bucket's answer to a request
// CloudFront's cache couldn't answer, before CloudFront caches it. It does what worker/sites.js serveDocument()
// does for a hostname in FILES_HOSTS: every file found (a 2xx or 304 answer to a GET or HEAD) gets
// X-Robots-Tag: noindex, so search engines list the meeting's page, with its summary, rather than the file. A
// rel="canonical" Link header to the page isn't enough: search engines take it as a hint for a duplicate, and a
// meeting's page isn't a copy of its PDF, so they list the PDF anyway. Everything else is the bucket's answer as
// it gave it.
//
// The header is cached with the file: the distribution keeps a file a day at most, then asks the bucket again.
import { noindexAnswer } from "../sites.js";

export function documentsHandler(event) {
  const { request, response } = event.Records[0].cf;
  if (noindexAnswer(request.method, Number(response.status))) {
    response.headers["x-robots-tag"] = [{ key: "X-Robots-Tag", value: "noindex" }];
  }
  return response;
}
