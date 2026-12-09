// Where a build's files are kept in the sites bucket: the store every site shares ("blobs/"), or the site's own
// ("sites/<host>/blobs/"), as its manifest says (pipeline/deploy.py publish()). A manifest written before they
// could be either names neither, and one naming anywhere else isn't believed: the shared store is read.
export function blobPrefix(manifest, host) {
  return manifest?.blobs === `sites/${host}/blobs/` ? manifest.blobs : "blobs/";
}
