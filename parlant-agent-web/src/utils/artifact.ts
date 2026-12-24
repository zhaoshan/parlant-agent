/** 从 raw_ref（/api/traces/{trace}/artifacts/{id}）或 artifact_id 解析 artifact id */
export function resolveArtifactId(rawRef?: string | null, artifactId?: string | null): string {
  const direct = (artifactId ?? '').trim()
  if (direct) return direct
  const tail = (rawRef ?? '').trim().split('/').filter(Boolean).pop() ?? ''
  return /^art_[A-Za-z0-9]+$/.test(tail) ? tail : ''
}
