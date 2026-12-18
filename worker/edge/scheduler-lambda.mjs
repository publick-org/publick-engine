// The AWS side of scheduler-jobs.mjs: the scheduler's Lambda function, made from this file and the AWS SDK clients
// it uses (bundled with it by build.mjs). Its handler is scheduler-lambda.handler. It takes two kinds of event:
// a schedule's {job, at} (EventBridge Scheduler, one schedule a job; "home" every 20 minutes), and the uptime
// queue's messages (SQS records; the event source mapping gives one at a time).
//
// Environment: what scheduler-jobs.mjs reads (SCHEDULER_MODE, REPOSITORY, WORKFLOW, BRANCH, ENGINE_REPOSITORY,
// RELEASE_WORKFLOW, ENGINE_WORKFLOW, RECORDINGS_WORKFLOW, ARCHIVE_WORKFLOW, ALERT_ASSIGNEE, optionally
// COVERAGE_WORKFLOW, SITEMAP_URL, SEARCH_CONSOLE_SITE and UPTIME_PATH); MARKS_TABLE, the marks table; UPTIME_QUEUE_URL, the uptime queue; and
// GITHUB_TOKEN_PARAMETER and SEARCH_CONSOLE_PARAMETER, the names of the SSM SecureString parameters holding the
// GitHub token (or a GitHub App's key, as JSON) and the Search Console service account's JSON key. A parameter
// whose value is still "set-by-hand" (a placeholder) counts as not set. They're read only when SCHEDULER_MODE is "on", and again
// every SECRETS_TTL_MS, so a replaced token is used within minutes.
//
// One uptime batch takes up to about 105 seconds when every site times out (five rounds of 10 s, the 5 s wait, five
// more): give the function at least 3 minutes, and the queue a visibility timeout six times that.
//
// It needs ssm:GetParameters on the two parameters (and kms:Decrypt on their key, if not AWS's own);
// dynamodb:GetItem, PutItem, UpdateItem and DeleteItem on the marks table; sqs:SendMessage on the uptime queue, with what its
// event source mapping needs to receive from it.
import { makeMarks, makeScheduler } from "./scheduler-jobs.mjs";

const SECRETS_TTL_MS = 10 * 60_000;
const PLACEHOLDER = "set-by-hand";

async function documentClient() {
  const { DynamoDBClient } = await import("@aws-sdk/client-dynamodb");
  const lib = await import("@aws-sdk/lib-dynamodb");
  const doc = lib.DynamoDBDocumentClient.from(new DynamoDBClient({}), { marshallOptions: { removeUndefinedValues: true } });
  return {
    get: (input) => doc.send(new lib.GetCommand(input)),
    put: (input) => doc.send(new lib.PutCommand(input)),
    update: (input) => doc.send(new lib.UpdateCommand(input)),
    delete: (input) => doc.send(new lib.DeleteCommand(input)),
  };
}

// The two secrets, read together, kept for SECRETS_TTL_MS.
async function secretsReader(names) {
  const { SSMClient, GetParametersCommand } = await import("@aws-sdk/client-ssm");
  const ssm = new SSMClient({});
  let cached = null;
  return async () => {
    if (cached && Date.now() - cached.at < SECRETS_TTL_MS) return cached.values;
    const wanted = Object.values(names).filter(Boolean);
    const out = wanted.length ? await ssm.send(new GetParametersCommand({ Names: wanted, WithDecryption: true })) : {};
    const byName = Object.fromEntries((out.Parameters || []).map((p) => [p.Name, p.Value]));
    const values = Object.fromEntries(Object.entries(names).map(([key, name]) => {
      const value = (byName[name] || "").trim();
      return [key, value === PLACEHOLDER ? "" : value];
    }));
    cached = { at: Date.now(), values };
    return values;
  };
}

// Puts messages on the uptime queue, one request for up to ten; throws if any isn't taken.
async function queueSender(url) {
  if (!url) throw new Error("UPTIME_QUEUE_URL isn't set");
  const { SQSClient, SendMessageBatchCommand } = await import("@aws-sdk/client-sqs");
  const sqs = new SQSClient({});
  return async (bodies) => {
    const out = await sqs.send(new SendMessageBatchCommand({
      QueueUrl: url, Entries: bodies.map((body, i) => ({ Id: String(i), MessageBody: JSON.stringify(body) })),
    }));
    if (out.Failed?.length) throw new Error(`${out.Failed.length} of ${bodies.length} messages weren't taken: ${out.Failed[0].Code}`);
  };
}

let scheduler = null;
export async function handler(event) {
  if (!scheduler) {
    const env = process.env;
    try {
      if (!env.MARKS_TABLE) throw new Error("MARKS_TABLE isn't set");
      scheduler = makeScheduler({
        env,
        secrets: await secretsReader({ github: env.GITHUB_TOKEN_PARAMETER, searchConsole: env.SEARCH_CONSOLE_PARAMETER }),
        enqueue: await queueSender(env.UPTIME_QUEUE_URL),
        marks: makeMarks({ db: await documentClient(), table: env.MARKS_TABLE }),
      });
    } catch (error) {
      console.error(`FAILED: the scheduler's function can't start: ${error.message}`);
      throw error;
    }
  }
  if (Array.isArray(event?.Records)) {
    const results = [];
    for (const record of event.Records) results.push(await scheduler.check(JSON.parse(record.body)));
    return results;
  }
  if (event?.job) return scheduler.run(event);
  throw new Error("the scheduler's function takes its schedules' {job, at} and its uptime queue's messages");
}
