// The AWS side of forms.mjs: the forms' Lambda function, a regional one behind its function URL, made from this
// file and the AWS SDK clients it uses (bundled with it by build.mjs). Its handler is forms-lambda.handler. The same
// function takes SES's bounce and complaint events from an EventBridge rule (forms-events.mjs): an event from
// aws.ses, which only a direct invocation can give, as the function URL's requests come as HTTP events.
//
// Environment: what forms.mjs reads (ORIGIN_SECRET, SITES_DOMAIN, ALERTS_FROM, ALERTS_HOOK_SECRET,
// ALERTS_TOKEN_SECRET, DIGEST_FROM, DIGEST_TOKEN_SECRET, optionally SES_CONFIGURATION_SET); the five tables'
// names (FOLLOWS_TABLE, READERS_TABLE, SENDS_TABLE, DELIVERIES_TABLE, SUBSCRIBERS_TABLE: forms-store.mjs); and
// SITES_BUCKET with SITES_REGION, its region. The tables and SES are in the function's own region (AWS_REGION),
// or SES in SES_REGION if that's set.
//
// The digest's function is made from the same file, with the handler forms-lambda.digest (digest-sender.mjs): its
// schedule's events (from aws.events) plan a run, its queue's messages (SQS records, one to an invocation) each send
// a town, and an event {digestTest: {host, to}}, invoked by hand, sends a test. Its environment is the forms', with
// DIGEST_SEND, optionally DIGEST_SEND_RATE, and DIGEST_QUEUE_URL, its queue; ORIGIN_SECRET and the alerts' aren't read.
// It needs s3:ListBucket and s3:GetObject as the forms do, dynamodb:GetItem, PutItem, UpdateItem, DeleteItem and
// Query on the subscribers, sends and deliveries tables, ses:SendEmail as the forms do, and sqs:SendMessage on
// its queue (with what its event source mapping needs to receive from it).
//
// The function needs s3:GetObject on the bucket's sites/*/current.json and the build files (blobs/* and
// sites/*/blobs/*), and ListBucket on the bucket, so a hostname with no site is a 404 and not a 403, and to list
// the sites for the towns that share a name (makeNamesakes() in worker/alerts.js);
// dynamodb:GetItem, PutItem, UpdateItem, DeleteItem and Query on the five tables and their indexes; and
// ses:SendEmail on the sending identities (and the configuration set, if one is named).
import { makeForms } from "./forms.mjs";
import { makeDigestSender } from "./digest-sender.mjs";
import { makeEvents } from "./forms-events.mjs";
import { makeStore, tableNames } from "./forms-store.mjs";
import { bucketReader } from "./s3.mjs";

async function documentClient() {
  const { DynamoDBClient } = await import("@aws-sdk/client-dynamodb");
  const lib = await import("@aws-sdk/lib-dynamodb");
  const doc = lib.DynamoDBDocumentClient.from(new DynamoDBClient({}), { marshallOptions: { removeUndefinedValues: true } });
  return {
    get: (input) => doc.send(new lib.GetCommand(input)),
    put: (input) => doc.send(new lib.PutCommand(input)),
    update: (input) => doc.send(new lib.UpdateCommand(input)),
    delete: (input) => doc.send(new lib.DeleteCommand(input)),
    query: (input) => doc.send(new lib.QueryCommand(input)),
  };
}

async function emailSender(region) {
  const { SESv2Client, SendEmailCommand } = await import("@aws-sdk/client-sesv2");
  const ses = new SESv2Client(region ? { region } : {});
  return (input) => ses.send(new SendEmailCommand(input));
}

let forms = null;
let events = null;
export async function handler(event) {
  if (event?.source === "aws.ses" && !event.requestContext) {
    // Its settings missing: thrown, so Lambda tries again, and then keeps the event on its on-failure queue.
    events ||= makeEvents({ store: makeStore({ db: await documentClient(), tables: tableNames(process.env) }) });
    return events(event);
  }
  if (!forms) {
    const env = process.env;
    try {
      forms = makeForms({
        env,
        store: makeStore({ db: await documentClient(), tables: tableNames(env) }),
        getObject: await bucketReader(env.SITES_BUCKET, env.SITES_REGION || env.AWS_REGION),
        listHosts: await hostLister(env.SITES_BUCKET, env.SITES_REGION || env.AWS_REGION),
        sendEmail: await emailSender(env.SES_REGION),
      });
    } catch (error) {
      // Its settings missing: every request is a 503 until they're set, and the log says which.
      console.error(`FAILED: the forms' function can't start: ${error.message}`);
      return { statusCode: 503, headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" },
               body: "This is temporarily unavailable. Please try again in a minute." };
    }
  }
  return forms(event);
}

// The hostnames with a folder in the sites bucket (sites/<host>/), every page of them.
async function hostLister(bucket, region) {
  if (!bucket || !region) throw new Error("the sites bucket and its region are needed");
  const { S3Client, ListObjectsV2Command } = await import("@aws-sdk/client-s3");
  const s3 = new S3Client({ region });
  return async () => {
    const hosts = [];
    let token;
    do {
      const out = await s3.send(new ListObjectsV2Command({ Bucket: bucket, Prefix: "sites/", Delimiter: "/", ...(token ? { ContinuationToken: token } : {}) }));
      for (const { Prefix } of out.CommonPrefixes || []) hosts.push(Prefix.slice("sites/".length, -1));
      token = out.IsTruncated ? out.NextContinuationToken : undefined;
    } while (token);
    return hosts;
  };
}

// Puts messages on the digest's queue, one request for up to ten; throws if any isn't taken.
async function queueSender(url) {
  if (!url) throw new Error("DIGEST_QUEUE_URL isn't set");
  const { SQSClient, SendMessageBatchCommand } = await import("@aws-sdk/client-sqs");
  const sqs = new SQSClient({});
  return async (bodies) => {
    const out = await sqs.send(new SendMessageBatchCommand({
      QueueUrl: url, Entries: bodies.map((body, i) => ({ Id: String(i), MessageBody: JSON.stringify(body) })),
    }));
    if (out.Failed?.length) throw new Error(`${out.Failed.length} of ${bodies.length} messages weren't taken: ${out.Failed[0].Code}`);
  };
}

let digestSender = null;
export async function digest(event, context) {
  const env = process.env;
  if (!digestSender) {
    try {
      digestSender = makeDigestSender({
        env,
        store: makeStore({ db: await documentClient(), tables: tableNames(env) }),
        getObject: await bucketReader(env.SITES_BUCKET, env.SITES_REGION || env.AWS_REGION),
        listHosts: await hostLister(env.SITES_BUCKET, env.SITES_REGION || env.AWS_REGION),
        sendEmail: await emailSender(env.SES_REGION),
        enqueue: await queueSender(env.DIGEST_QUEUE_URL),
      });
    } catch (error) {
      console.error(`FAILED: the digest's function can't start: ${error.message}`);
      throw error;
    }
  }
  const remaining = () => context?.getRemainingTimeInMillis?.() ?? Infinity;
  if (event?.digestTest) return digestSender.test(event.digestTest);
  if (Array.isArray(event?.Records)) {
    const results = [];
    for (const record of event.Records) results.push(await digestSender.sendTown(JSON.parse(record.body), remaining));
    return results;
  }
  if (event?.source === "aws.events") return digestSender.plan(new Date(event.time || Date.now()));
  throw new Error("the digest's function takes its schedule's events, its queue's messages, or a test");
}
