// Builds the edge's release files into the folder given (dist/edge by default):
//
//   viewer.js         the sites' CloudFront Function, as it is: CloudFront runs one file with no imports.
//   lambda.mjs        the Lambda package's code (lambda.mjs here, with origin.mjs, updater.mjs, documents.mjs,
//                     ../sites.js and the AWS SDK clients it uses, in one file), for three functions:
//                     lambda.originRequest, lambda.updateStore and lambda.documentsResponse. The package is this
//                     file and, for Lambda@Edge, its config.json.
//   forms-viewer.js   the form behaviors' CloudFront Function, as it is.
//   forms-lambda.mjs  the forms' Lambda package's code (forms-lambda.mjs here, with forms.mjs, forms-store.mjs, the
//                     Worker's alerts.js and digest.js it reuses, and the SDK clients it uses), for the function
//                     forms-lambda.handler. The package is this file alone.
//   scheduler-lambda.mjs  the scheduler's Lambda package's code (scheduler-lambda.mjs here, with scheduler-jobs.mjs,
//                     the Worker's scheduler.js and search.js it reuses, and the SDK clients it uses), for the function
//                     scheduler-lambda.handler. The package is this file alone.
//
// The SDK is bundled, not taken from Lambda's runtime, so a release runs the versions locked in
// package-lock.json, and the KeyValueStore client has the SigV4A signer it needs. Run `npm ci --ignore-scripts`
// here first. The same lock gives the same files.
import { copyFile, mkdir } from "node:fs/promises";
import { resolve } from "node:path";
import { build } from "esbuild";

const here = new URL(".", import.meta.url).pathname;
const out = resolve(process.argv[2] || resolve(here, "../../dist/edge"));
await mkdir(out, { recursive: true });
for (const file of ["viewer.js", "forms-viewer.js"]) await copyFile(resolve(here, file), resolve(out, file));
for (const file of ["lambda.mjs", "forms-lambda.mjs", "scheduler-lambda.mjs"]) {
  await build({
    entryPoints: [resolve(here, file)],
    outfile: resolve(out, file),
    bundle: true,
    platform: "node",
    target: "node22",
    format: "esm",
    minify: true,
    legalComments: "eof",
    // Some of the SDK's packages are CommonJS and require Node's own modules.
    banner: { js: "import { createRequire as __publickRequire } from 'node:module'; const require = __publickRequire(import.meta.url);" },
    logLevel: "warning",
  });
}
console.log(`Built viewer.js, lambda.mjs, forms-viewer.js, forms-lambda.mjs and scheduler-lambda.mjs in ${out}.`);
