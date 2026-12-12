// The sites bucket's reader for the edge's Lambda functions (lambda.mjs, forms-lambda.mjs), made from the AWS SDK:
// getObject(key) is the object's body as a string, or null if there is none, and throws if the bucket can't be
// read. getObject(key, { bytes }) reads the object's first `bytes` only.
export async function bucketReader(bucket, region) {
  if (!bucket || !region) throw new Error("the sites bucket and its region are needed");
  const { S3Client, GetObjectCommand } = await import("@aws-sdk/client-s3");
  const s3 = new S3Client({ region });
  return async (key, { bytes } = {}) => {
    try {
      const object = await s3.send(new GetObjectCommand({ Bucket: bucket, Key: key, ...(bytes ? { Range: `bytes=0-${bytes - 1}` } : {}) }));
      return await object.Body.transformToString();
    } catch (error) {
      if (error.name === "NoSuchKey" || error.$metadata?.httpStatusCode === 404) return null;
      throw error;
    }
  };
}
