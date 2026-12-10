// The AWS side of origin.mjs and updater.mjs: their readers and writers, made from the AWS SDK (bundled with this
// file by build.mjs). Two functions are made from this one package:
//
//   lambda.originRequest  the distribution's Lambda@Edge function, on origin request. Lambda@Edge has no
//                         environment variables, so the package carries config.json, written when it's built:
//                         {"bucket": the sites bucket, "region": its region}.
//   lambda.updateStore    the store's updater, on the queue of the bucket's current.json notices, with the
//                         environment variables SITES_BUCKET, SITES_REGION and KVS_ARN (the store's ARN).
//   lambda.documentsResponse  the documents host's Lambda@Edge function, on origin response (documents.mjs): its
//                         config.json is {"bucket": the sites bucket, "region": its region, "host": the documents'
//                         hostname}, and it needs s3:GetObject on the bucket's files/<host>/*.
//
// The origin function needs s3:GetObject on the bucket's builds and blobs. The updater needs it on each site's
// current.json, and ListBucket on the bucket, without a prefix condition (S3 checks it for a missing key with no
// prefix), so a key the bucket hasn't got is a 404 and not a 403: it deletes a site from the store only on a 404. The updater also needs
// cloudfront-keyvaluestore:DescribeKeyValueStore, GetKey and UpdateKeys on the store; its requests are signed
// with SigV4A, which @aws-sdk/signature-v4a adds to the SDK.
import { readFileSync } from "node:fs";

import { makeDocumentsHandler } from "./documents.mjs";
import { makeHandler } from "./origin.mjs";
import { bucketReader } from "./s3.mjs";
import { makeUpdater } from "./updater.mjs";

function packaged() {
  try {
    return JSON.parse(readFileSync(new URL("./config.json", import.meta.url), "utf8"));
  } catch {
    return {};
  }
}

let origin = null;
export async function originRequest(event) {
  if (!origin) {
    const config = packaged();
    origin = makeHandler({ getObject: await bucketReader(config.bucket, config.region) });
  }
  return origin(event);
}

// The Link header is never worth a file: whatever fails here (the package's config, the bucket's reader), the
// bucket's answer goes on as it came. A list the function may not read (S3's 403 without ListBucket on the
// bucket) is no list.
let documents = null;
export async function documentsResponse(event) {
  try {
    if (!documents) {
      const config = packaged();
      const read = await bucketReader(config.bucket, config.region);
      const getObject = async (key) => {
        try {
          return await read(key);
        } catch (error) {
          if (error.name === "AccessDenied" || error.$metadata?.httpStatusCode === 403) return null;
          throw error;
        }
      };
      documents = makeDocumentsHandler({ getObject, host: config.host });
    }
    return await documents(event);
  } catch (error) {
    console.error(`documents: ${error.stack || error.message}`);
    return event.Records[0].cf.response;
  }
}

async function keyValueStore(arn) {
  await import("@aws-sdk/signature-v4a");
  const kvs = await import("@aws-sdk/client-cloudfront-keyvaluestore");
  const client = new kvs.CloudFrontKeyValueStoreClient({ region: "us-east-1" });
  const conflict = (error) => ["ConflictException", "PreconditionFailed", "PreconditionFailedException"].includes(error.name) ||
    [409, 412].includes(error.$metadata?.httpStatusCode);
  return {
    async etag() {
      return (await client.send(new kvs.DescribeKeyValueStoreCommand({ KvsARN: arn }))).ETag;
    },
    async update({ ifMatch, puts, deletes }) {
      // A key the store hasn't got can't be deleted: a site removed before the store first had it.
      const present = [];
      for (const { key } of deletes) {
        try {
          await client.send(new kvs.GetKeyCommand({ KvsARN: arn, Key: key }));
          present.push({ Key: key });
        } catch (error) {
          if (error.name !== "ResourceNotFoundException") throw error;
        }
      }
      if (!puts.length && !present.length) return ifMatch;
      try {
        const result = await client.send(new kvs.UpdateKeysCommand({
          KvsARN: arn, IfMatch: ifMatch, Puts: puts.map(({ key, value }) => ({ Key: key, Value: value })), Deletes: present,
        }));
        return result.ETag;
      } catch (error) {
        if (conflict(error)) error.conflict = true;
        throw error;
      }
    },
  };
}

let updater = null;
export async function updateStore(event) {
  if (!updater) {
    updater = makeUpdater({
      getObject: await bucketReader(process.env.SITES_BUCKET, process.env.SITES_REGION),
      store: await keyValueStore(process.env.KVS_ARN),
    });
  }
  return updater(event);
}
