// The CloudFront Function, on viewer request (cloudfront-js-2.0), of the cache behaviors that send a site's forms
// (/digest/subscribe, /alerts/follow and the others: forms.mjs) to the forms' Lambda function. The Lambda's
// function URL must be asked by its own hostname, so the site's is passed on in HOST_HEADER, lower case and without
// a port, as forms.mjs reads it; one a visitor sends is replaced. A request that isn't a POST is answered here.
//
// CloudFront adds the origin's secret header (forms.mjs ORIGIN_SECRET_HEADER) after this function, over any a
// visitor sends; this removes one too, so none can reach the Lambda from a visitor whatever the settings.
//
// Like viewer.js, it runs with no modules, timers or environment, in at most 10 KB, and has no for...of.

const HOST_HEADER = "x-publick-host";
const SECRET_HEADER = "x-publick-origin-secret";

function handler(event) {
  const request = event.request;
  if (request.method !== "POST") {
    return {
      statusCode: 405,
      headers: {
        allow: { value: "POST" },
        "cache-control": { value: "no-store" },
        "content-type": { value: "text/plain; charset=utf-8" },
        "strict-transport-security": { value: "max-age=31536000" },
        "x-content-type-options": { value: "nosniff" },
      },
      body: { encoding: "text", data: "Method not allowed" },
    };
  }
  const named = request.headers.host;
  request.headers[HOST_HEADER] = { value: (named ? named.value : "").toLowerCase().replace(/:\d*$/, "") };
  delete request.headers[SECRET_HEADER];
  return request;
}
