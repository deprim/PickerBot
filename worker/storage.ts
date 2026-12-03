interface StorageMetadata {storage?:string;}
interface StorageRow {key:string;payload:string;}

function bucketKey(key:string):string {
  let hash=2166136261;
  for(const byte of new TextEncoder().encode(key)) hash=Math.imul(hash^byte,16777619)>>>0;
  return `bucket:${hash%8192}`;
}

/** Translate exact feature keys into unique snapshot storage keys. */
export function storageKeys(rawKeys:string[],metadata:StorageMetadata):string[] {
  return [...new Set(metadata.storage==='fnv1a8192'?rawKeys.map(bucketKey):rawKeys)];
}

/** Decode both legacy exact rows and bucket payloads for model evaluation. */
export function decodeEntries(rows:StorageRow[],metadata:StorageMetadata):Map<string,any> {
  const entries=new Map<string,any>();
  for(const row of rows) {
    const payload=JSON.parse(row.payload);
    if(metadata.storage==='fnv1a8192') {
      for(const [key,value] of Object.entries(payload)) entries.set(key,value);
    } else entries.set(row.key,payload);
  }
  return entries;
}
