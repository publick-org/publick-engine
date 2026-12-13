// Where the forms' Lambda (forms.mjs) keeps the alerts' follows and the weekly digest's subscribers: DynamoDB, on
// demand, in the five tables below, whose names come from the environment. Every read is by a table's key or one
// of its indexes, never a scan, and none goes through every town: a town's send reads the readers of each key its
// new mentions name, and a reader's page reads that reader's rows.
//
//   FOLLOWS_TABLE      One item an address or street followed (the D1 table follows, worker/alerts.sql).
//                      Key: email (S, partition), follow (S, sort): "<town>#<kind>#<key>", "salem-ma#address#62 MAIN ST".
//                      Attributes: town, kind, key, lang, token (the SHA-256 of the confirmation token), created_at
//                      and confirmed_at (ISO times), expires_at (only while unconfirmed).
//                      Index by_follow: follow (S, partition), projecting confirmed_at: a town's readers of a key.
//                      Index by_token: token (S, partition), projecting all: the follow a confirmation link names.
//                      TTL: expires_at.
//   READERS_TABLE      One item a reader who has been sent an alert and still follows something.
//                      Key: email (S, partition). Attribute: manage (the SHA-256 of the reader's HMAC token).
//                      Index by_manage: manage (S, partition), keys only.
//   SENDS_TABLE        Each town's last send of alerts. Key: town (S, partition). Attributes: through (ISO time), day.
//                      And each digest list's send of its newest issue, under "digest#<list>": week (the issue's
//                      Monday), state (sending, partial or sent), at (ISO time: when it started, or last went on, or
//                      ended), count and failed (the emails sent, and not), cursor (the address a send stopped after).
//   DELIVERIES_TABLE   Each alert and digest email, recorded before it's sent so none goes twice; the newest
//                      mention of a town each address has been sent an alert of; and each address's count of
//                      confirmation emails a day.
//                      Key: email (S, partition), delivery (S, sort): "alert#<town>#<day>", "alert#<town>",
//                      "digest#<list>#<week>" or "confirm#<day>".
//                      Attributes: through (ISO time, on "alert#<town>"), count (on "confirm#<day>"), expires_at.
//                      TTL: expires_at.
//   SUBSCRIBERS_TABLE  One item an address on a town's digest list.
//                      Key: list (S, partition): "<town>-<lang>", "salem-ma-en"; email (S, sort).
//                      Attributes: state (unconfirmed, confirmed or suppressed;
//                      an unsubscribe deletes the item), token (the SHA-256 of
//                      the confirmation token), unsubscribe (the SHA-256 of the subscription's unsubscribe token,
//                      once confirmed), created_at and confirmed_at (ISO times), expires_at (only while unconfirmed).
//                      Index by_token: token (S, partition), projecting all.
//                      Index by_unsubscribe: unsubscribe (S, partition), keys only.
//                      TTL: expires_at.
//
// expires_at is in seconds since 1970, as DynamoDB's TTL reads it. DynamoDB deletes an expired item some time
// later, up to a few days, so every read here treats an item past its expires_at as gone already.
//
// makeStore({ db, tables }) takes DynamoDB's document client as five calls, db.get, db.put, db.update, db.delete
// and db.query, each taking the input of the command of that name (GetCommand and so on, @aws-sdk/lib-dynamodb)
// and giving its output, and the five tables' names (tableNames(env)). forms-lambda.mjs gives it AWS's.

// The tables, as above: each one's key, its indexes (their key and the attributes they project), and its TTL
// attribute. The tests' DynamoDB is made from these.
export const TABLES = {
  follows: {
    env: "FOLLOWS_TABLE", key: ["email", "follow"], ttl: "expires_at",
    indexes: { by_follow: { key: ["follow"], project: ["confirmed_at"] }, by_token: { key: ["token"], project: "ALL" } },
  },
  readers: { env: "READERS_TABLE", key: ["email"], indexes: { by_manage: { key: ["manage"], project: [] } } },
  sends: { env: "SENDS_TABLE", key: ["town"] },
  deliveries: { env: "DELIVERIES_TABLE", key: ["email", "delivery"], ttl: "expires_at" },
  subscribers: {
    env: "SUBSCRIBERS_TABLE", key: ["list", "email"], ttl: "expires_at",
    indexes: { by_token: { key: ["token"], project: "ALL" }, by_unsubscribe: { key: ["unsubscribe"], project: [] } },
  },
};

// The tables' names, from the environment; an error naming those that aren't set.
export function tableNames(env) {
  const names = Object.fromEntries(Object.entries(TABLES).map(([name, table]) => [name, env[table.env]]));
  const missing = Object.entries(TABLES).filter(([name]) => !names[name]).map(([, table]) => table.env);
  if (missing.length) throw new Error(`${missing.join(", ")} isn't set`);
  return names;
}

export const followId = (town, kind, key) => `${town}#${kind}#${key}`;

// Seconds since 1970, for expires_at.
export const epoch = (date) => Math.floor(date.getTime() / 1000);

// Whether an item is still there: not past its expires_at, which DynamoDB may not have acted on yet.
export function live(item, now) {
  return Boolean(item) && !(item.expires_at <= epoch(now));
}

// Every attribute named in an expression is named by a placeholder, "#state" for state, since DynamoDB keeps
// many plain words (state, count, day, key) for itself.
function names(...attributes) {
  return Object.fromEntries(attributes.map((a) => [`#${a}`, a]));
}

export function makeStore({ db, tables }) {
  const t = tables;

  // The update's or delete's condition held: true; it didn't: false.
  async function conditional(call) {
    try {
      await call;
      return true;
    } catch (error) {
      if (error?.name === "ConditionalCheckFailedException") return false;
      throw error;
    }
  }

  // An update's or delete's item as it was before it (ReturnValues ALL_OLD), {} if there was none; null if its
  // condition didn't hold.
  async function before(call) {
    try {
      return (await call).Attributes || {};
    } catch (error) {
      if (error?.name === "ConditionalCheckFailedException") return null;
      throw error;
    }
  }

  // Every page of a query's items.
  async function all(input) {
    const items = [];
    let start;
    do {
      const out = await db.query({ ...input, ...(start ? { ExclusiveStartKey: start } : {}) });
      items.push(...(out.Items || []));
      start = out.LastEvaluatedKey;
    } while (start);
    return items;
  }

  // The one item an index has for a value (a token's hash), or null.
  async function byIndex(table, index, attribute, value) {
    const out = await db.query({
      TableName: table, IndexName: index, KeyConditionExpression: `#${attribute} = :v`,
      ExpressionAttributeNames: names(attribute), ExpressionAttributeValues: { ":v": value }, Limit: 1,
    });
    return out.Items?.[0] || null;
  }

  async function get(table, key) {
    const out = await db.get({ TableName: table, Key: key, ConsistentRead: true });
    return out.Item || null;
  }

  const ofEmail = (table, email) => all({
    TableName: table, KeyConditionExpression: "#email = :email", ExpressionAttributeNames: names("email"),
    ExpressionAttributeValues: { ":email": email }, ConsistentRead: true,
  });

  return {
    // ---- Alerts ----------------------------------------------------------------

    follow: (email, town, kind, key) => get(t.follows, { email, follow: followId(town, kind, key) }),

    follows: (email) => ofEmail(t.follows, email),

    // Asks for a follow (again), with a new token: false if it was confirmed meanwhile, and is left as it is.
    saveFollow({ email, town, kind, key, lang, token, createdAt, expiresAt }) {
      return conditional(db.update({
        TableName: t.follows, Key: { email, follow: followId(town, kind, key) },
        UpdateExpression: "SET #town = :town, #kind = :kind, #key = :key, #lang = :lang, #token = :token, "
          + "#created_at = :created, #expires_at = :expires",
        ConditionExpression: "attribute_not_exists(#confirmed_at)",
        ExpressionAttributeNames: names("town", "kind", "key", "lang", "token", "created_at", "expires_at", "confirmed_at"),
        ExpressionAttributeValues: { ":town": town, ":kind": kind, ":key": key, ":lang": lang, ":token": token,
                                     ":created": createdAt, ":expires": expiresAt },
      }));
    },

    followByToken: (token) => byIndex(t.follows, "by_token", "token", token),

    // Confirms the follow, if its token is still the one given: false if it isn't, else {first}, whether this
    // confirmed it (rather than one before it), decided by the update itself, so two at once can't both be first.
    async confirmFollow(email, follow, token, confirmedAt) {
      const old = await before(db.update({
        TableName: t.follows, Key: { email, follow },
        UpdateExpression: "SET #confirmed_at = if_not_exists(#confirmed_at, :now) REMOVE #expires_at",
        ConditionExpression: "#token = :token",
        ExpressionAttributeNames: names("confirmed_at", "expires_at", "token"),
        ExpressionAttributeValues: { ":now": confirmedAt, ":token": token }, ReturnValues: "ALL_OLD",
      }));
      return old && { first: !old.confirmed_at };
    },

    removeFollow: (email, follow) => db.delete({ TableName: t.follows, Key: { email, follow } }),

    // The addresses following a town's key, confirmed.
    async followers(town, kind, key) {
      const items = await all({
        TableName: t.follows, IndexName: "by_follow", KeyConditionExpression: "#follow = :follow",
        ExpressionAttributeNames: names("follow"), ExpressionAttributeValues: { ":follow": followId(town, kind, key) },
      });
      return items.filter((item) => item.confirmed_at).map((item) => item.email);
    },

    async reader(manage) {
      return (await byIndex(t.readers, "by_manage", "manage", manage))?.email || null;
    },

    saveReader: (email, manage) => db.put({ TableName: t.readers, Item: { email, manage } }),

    removeReader: (email) => db.delete({ TableName: t.readers, Key: { email } }),

    // Everything about a reader of alerts: their follows, deliveries and confirmation counts, and their token.
    async forget(email) {
      for (const item of await ofEmail(t.follows, email)) await db.delete({ TableName: t.follows, Key: { email, follow: item.follow } });
      for (const item of await ofEmail(t.deliveries, email)) {
        await db.delete({ TableName: t.deliveries, Key: { email, delivery: item.delivery } });
      }
      await db.delete({ TableName: t.readers, Key: { email } });
    },

    lastSend: (town) => get(t.sends, { town }),

    // The newest mention a town's sends have covered, its day left as it was.
    sendThrough(town, through) {
      return db.update({
        TableName: t.sends, Key: { town }, UpdateExpression: "SET #through = :through",
        ExpressionAttributeNames: names("through"), ExpressionAttributeValues: { ":through": through },
      });
    },

    sent: (town, through, day) => db.put({ TableName: t.sends, Item: { town, through, day } }),

    // Records an alert email before it's sent: false if it was already, by an earlier try.
    recordDelivery(email, town, day, expiresAt) {
      return conditional(db.put({
        TableName: t.deliveries, Item: { email, delivery: `alert#${town}#${day}`, expires_at: expiresAt },
        ConditionExpression: "attribute_not_exists(#email)", ExpressionAttributeNames: names("email"),
      }));
    },

    removeDelivery: (email, town, day) => db.delete({ TableName: t.deliveries, Key: { email, delivery: `alert#${town}#${day}` } }),

    // The newest mention of a town a reader has been sent an alert of (an ISO time), or null.
    async alertsThrough(email, town, now) {
      const item = await get(t.deliveries, { email, delivery: `alert#${town}` });
      return live(item, now) ? item.through : null;
    },

    // Keeps, once SES has taken a reader's alert, the newest mention it covered (`through`, an ISO time, as
    // toISOString() writes it, so the strings compare as the times do), unless one newer is kept already.
    alertsSent(email, town, through, expiresAt) {
      return conditional(db.update({
        TableName: t.deliveries, Key: { email, delivery: `alert#${town}` },
        UpdateExpression: "SET #through = :through, #expires_at = :expires",
        ConditionExpression: "attribute_not_exists(#through) OR #through < :through",
        ExpressionAttributeNames: names("through", "expires_at"),
        ExpressionAttributeValues: { ":through": through, ":expires": expiresAt },
      }));
    },

    // Counts a confirmation email to an address on a day (UTC), alerts' and the digest's together: false, and
    // not counted, if it has had `limit` that day.
    takeConfirmation(email, day, limit, expiresAt) {
      return conditional(db.update({
        TableName: t.deliveries, Key: { email, delivery: `confirm#${day}` },
        UpdateExpression: "ADD #count :one SET #expires_at = :expires",
        ConditionExpression: "attribute_not_exists(#count) OR #count < :limit",
        ExpressionAttributeNames: names("count", "expires_at"),
        ExpressionAttributeValues: { ":one": 1, ":limit": limit, ":expires": expiresAt },
      }));
    },

    // ---- The digest ------------------------------------------------------------

    subscriber: (list, email) => get(t.subscribers, { list, email }),

    // Asks an address to confirm a list (again), with a new token: false if it's confirmed or suppressed meanwhile,
    // and is left as it is.
    saveSubscriber({ list, email, token, createdAt, expiresAt }) {
      return conditional(db.update({
        TableName: t.subscribers, Key: { list, email },
        UpdateExpression: "SET #state = :unconfirmed, #token = :token, #created_at = :created, #expires_at = :expires "
          + "REMOVE #confirmed_at, #unsubscribe",
        ConditionExpression: "attribute_not_exists(#state) OR #state = :unconfirmed OR #state = :unsubscribed",
        ExpressionAttributeNames: names("state", "token", "created_at", "expires_at", "confirmed_at", "unsubscribe"),
        ExpressionAttributeValues: { ":unconfirmed": "unconfirmed", ":unsubscribed": "unsubscribed", ":token": token,
                                     ":created": createdAt, ":expires": expiresAt },
      }));
    },

    // Deletes an address's request to join a list, if it's still unconfirmed.
    removeSubscriber(list, email) {
      return conditional(db.delete({
        TableName: t.subscribers, Key: { list, email }, ConditionExpression: "#state = :unconfirmed",
        ExpressionAttributeNames: names("state"), ExpressionAttributeValues: { ":unconfirmed": "unconfirmed" },
      }));
    },

    subscriberByToken: (token) => byIndex(t.subscribers, "by_token", "token", token),

    // Confirms a subscription, if its token is still the one given and it's unconfirmed (or confirmed already),
    // and keeps the hash of its unsubscribe token: false if it can't be, else {first}, whether this confirmed it
    // (rather than one before it), decided by the update itself, so two at once can't both be first.
    async confirmSubscriber(list, email, token, unsubscribe, confirmedAt) {
      const old = await before(db.update({
        TableName: t.subscribers, Key: { list, email },
        UpdateExpression: "SET #state = :confirmed, #confirmed_at = if_not_exists(#confirmed_at, :now), "
          + "#unsubscribe = :unsubscribe REMOVE #expires_at",
        ConditionExpression: "#token = :token AND #state = :unconfirmed OR #token = :token AND #state = :confirmed",
        ExpressionAttributeNames: names("state", "confirmed_at", "unsubscribe", "expires_at", "token"),
        ExpressionAttributeValues: { ":confirmed": "confirmed", ":unconfirmed": "unconfirmed", ":now": confirmedAt,
                                     ":unsubscribe": unsubscribe, ":token": token },
        ReturnValues: "ALL_OLD",
      }));
      return old && { first: old.state === "unconfirmed" };
    },

    // How many addresses have confirmed a list: DynamoDB's count, which reads the list's items (one query a page),
    // consistently, so a confirmation just kept is counted.
    async confirmedCount(list) {
      let count = 0, start;
      do {
        const out = await db.query({
          TableName: t.subscribers, KeyConditionExpression: "#list = :list", FilterExpression: "#state = :confirmed",
          Select: "COUNT", ConsistentRead: true, ExpressionAttributeNames: names("list", "state"),
          ExpressionAttributeValues: { ":list": list, ":confirmed": "confirmed" }, ...(start ? { ExclusiveStartKey: start } : {}),
        });
        count += out.Count || 0;
        start = out.LastEvaluatedKey;
      } while (start);
      return count;
    },

    subscriberByUnsubscribe: (unsubscribe) => byIndex(t.subscribers, "by_unsubscribe", "unsubscribe", unsubscribe),

    // Deletes a subscription, with both its tokens, so neither link does anything again and the address isn't
    // kept. One that's suppressed stays so.
    unsubscribeSubscriber(list, email) {
      return conditional(db.delete({
        TableName: t.subscribers, Key: { list, email },
        ConditionExpression: "#state = :confirmed OR #state = :unconfirmed",
        ExpressionAttributeNames: names("state"),
        ExpressionAttributeValues: { ":confirmed": "confirmed", ":unconfirmed": "unconfirmed" },
      }));
    },

    // Marks an address on a list as one not to email again (it bounced for good, or complained), whatever it was,
    // and drops its tokens: the signup sends it nothing more, and the digest's sender skips it.
    suppressSubscriber(list, email) {
      return db.update({
        TableName: t.subscribers, Key: { list, email },
        UpdateExpression: "SET #state = :suppressed REMOVE #token, #unsubscribe, #expires_at",
        ExpressionAttributeNames: names("state", "token", "unsubscribe", "expires_at"),
        ExpressionAttributeValues: { ":suppressed": "suppressed" },
      });
    },

    // ---- The digest's sends ------------------------------------------------------

    digestSend: (list) => get(t.sends, { town: `digest#${list}` }),

    // Starts a list's send of a week's issue: false if this week's is sent, or another send of it went on after
    // `staleBefore` (an ISO time) and is taken to be going still. A send left partial starts again at once.
    startDigestSend(list, week, at, staleBefore) {
      return conditional(db.put({
        TableName: t.sends, Item: { town: `digest#${list}`, week, state: "sending", at, count: 0 },
        ConditionExpression: "attribute_not_exists(#town) OR #week <> :week OR #state = :partial "
          + "OR #state = :sending AND #at < :stale",
        ExpressionAttributeNames: names("town", "week", "state", "at"),
        ExpressionAttributeValues: { ":week": week, ":partial": "partial", ":sending": "sending", ":stale": staleBefore },
      }));
    },

    // Marks a list's send of a week's issue as going on (sending), stopped with emails to try again (partial), or
    // done (sent), with its counts so far and where in the list it got to (cursor: the list's key it stopped after,
    // kept here and not on the queue, or null): false, and left, if another week's send has taken its place, or
    // this one is sent already.
    digestSendIs(list, week, state, at, { count = 0, failed = 0, cursor = null } = {}) {
      return conditional(db.update({
        TableName: t.sends, Key: { town: `digest#${list}` },
        UpdateExpression: `SET #state = :state, #at = :at, #count = :count, #failed = :failed${cursor ? ", #cursor = :cursor" : " REMOVE #cursor"}`,
        ConditionExpression: "#week = :week AND #state <> :sent",
        ExpressionAttributeNames: names("state", "at", "count", "failed", "cursor", "week"),
        ExpressionAttributeValues: { ":state": state, ":at": at, ":count": count, ":failed": failed, ":week": week, ":sent": "sent",
                                     ...(cursor ? { ":cursor": cursor } : {}) },
      }));
    },

    // Keeps the hash of a confirmed subscription's unsubscribe token, for one confirmed before it had one (an
    // address moved from another provider) or with a token from another secret.
    setUnsubscribe(list, email, unsubscribe) {
      return conditional(db.update({
        TableName: t.subscribers, Key: { list, email }, UpdateExpression: "SET #unsubscribe = :unsubscribe",
        ConditionExpression: "#state = :confirmed", ExpressionAttributeNames: names("unsubscribe", "state"),
        ExpressionAttributeValues: { ":unsubscribe": unsubscribe, ":confirmed": "confirmed" },
      }));
    },

    // Records a digest email before it's sent: false if it was already, by an earlier try.
    recordDigestDelivery(email, list, week, expiresAt) {
      return conditional(db.put({
        TableName: t.deliveries, Item: { email, delivery: `digest#${list}#${week}`, expires_at: expiresAt },
        ConditionExpression: "attribute_not_exists(#email)", ExpressionAttributeNames: names("email"),
      }));
    },

    removeDigestDelivery: (email, list, week) => db.delete({ TableName: t.deliveries, Key: { email, delivery: `digest#${list}#${week}` } }),

    // A page of a list's confirmed addresses, for the digest's sender: {emails, subscribers, cursor}, subscribers
    // being each one's {email, unsubscribe}, and cursor, if not null, the address to give back for the next page. A
    // page may hold fewer than `limit`, or none, before the last.
    async confirmedSubscribers(list, { limit = 500, cursor = null } = {}) {
      const out = await db.query({
        TableName: t.subscribers, KeyConditionExpression: "#list = :list", FilterExpression: "#state = :confirmed",
        ProjectionExpression: "#email, #unsubscribe", ExpressionAttributeNames: names("list", "state", "email", "unsubscribe"),
        ExpressionAttributeValues: { ":list": list, ":confirmed": "confirmed" }, Limit: limit,
        ...(cursor ? { ExclusiveStartKey: { list, email: cursor } } : {}),
      });
      const subscribers = (out.Items || []).map((item) => ({ email: item.email, unsubscribe: item.unsubscribe || null }));
      return { emails: subscribers.map((item) => item.email), subscribers, cursor: out.LastEvaluatedKey?.email || null };
    },
  };
}
