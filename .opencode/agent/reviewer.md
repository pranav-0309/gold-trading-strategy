description: Senior code-review agent powered by glm-5.3. Reviews code for plan conformance, correctness, security. Read-only.
model: ollama-cloud/glm-5.3
mode: build
tools:
  read: true
  glob: true
  grep: true
  bash: true
  list: true