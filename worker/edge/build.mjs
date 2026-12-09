// Builds the edge's release files into the folder given (dist/edge by default):
//
//   viewer.js   the CloudFront Function, as it is: CloudFront runs one file with no imports.
//   lambda.mjs  the Lambda package's code (lambda.mjs here, with origin.mjs, updater.mjs, ../sites.js and the
//               AWS SDK clients it uses, in one file), for both functions: lambda.originRequest and
//               lambda.updateStore. The package is this file and, for Lambda@Edge, its config.json.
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
await copyFile(resolve(here, "viewer.js"), resolve(out, "viewer.js"));
await build({
  entryPoints: [resolve(here, "lambda.mjs")],
  outfile: resolve(out, "lambda.mjs"),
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
console.log(`Built viewer.js and lambda.mjs in ${out}.`);
