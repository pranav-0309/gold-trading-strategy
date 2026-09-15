description: Implementation agent powered by glm-5.3-flash. Writes code from detailed specs.
model: ollama-cloud/glm-5.3-flash
mode: build
tools:
  write: true
  edit: true
  read: true
  glob: true
  grep: true
  bash: true
  webfetch: true
  list: true
  patch: true