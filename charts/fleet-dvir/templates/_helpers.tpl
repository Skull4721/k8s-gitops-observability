{{/* Chart name, truncated to the 63-character DNS label limit. */}}
{{- define "fleet-dvir.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/* Fully qualified app name. Short enough to leave room for "-postgresql-hl". */}}
{{- define "fleet-dvir.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 40 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 40 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 40 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{- define "fleet-dvir.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/* Labels shared by every object. */}}
{{- define "fleet-dvir.labels" -}}
helm.sh/chart: {{ include "fleet-dvir.chart" . }}
{{ include "fleet-dvir.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: fleet-dvir
{{- end }}

{{/* Release-wide selector labels (no component). */}}
{{- define "fleet-dvir.selectorLabels" -}}
app.kubernetes.io/name: {{ include "fleet-dvir.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/* Selector labels for one component: include "fleet-dvir.componentSelectorLabels" (dict "ctx" $ "component" "api") */}}
{{- define "fleet-dvir.componentSelectorLabels" -}}
{{ include "fleet-dvir.selectorLabels" .ctx }}
app.kubernetes.io/component: {{ .component }}
{{- end }}

{{- define "fleet-dvir.componentLabels" -}}
{{ include "fleet-dvir.labels" .ctx }}
app.kubernetes.io/component: {{ .component }}
{{- end }}

{{- define "fleet-dvir.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "fleet-dvir.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{/* Object names. */}}
{{- define "fleet-dvir.apiName" -}}{{ include "fleet-dvir.fullname" . }}-api{{- end }}
{{- define "fleet-dvir.webName" -}}{{ include "fleet-dvir.fullname" . }}-web{{- end }}
{{- define "fleet-dvir.postgresqlName" -}}{{ include "fleet-dvir.fullname" . }}-postgresql{{- end }}
{{- define "fleet-dvir.configName" -}}{{ include "fleet-dvir.fullname" . }}-config{{- end }}

{{- define "fleet-dvir.secretName" -}}
{{- if .Values.secrets.existingSecret }}
{{- .Values.secrets.existingSecret }}
{{- else }}
{{- include "fleet-dvir.fullname" . }}-secrets
{{- end }}
{{- end }}

{{/*
Image reference. Refuses "latest" and empty tags; a digest wins over a tag.
Usage: include "fleet-dvir.image" (dict "image" .Values.api.image "default" .Chart.AppVersion)
*/}}
{{- define "fleet-dvir.image" -}}
{{- $tag := default .default .image.tag | toString }}
{{- if .image.digest }}
{{- printf "%s@%s" .image.repository .image.digest }}
{{- else }}
{{- if or (eq $tag "latest") (eq $tag "") }}
{{- fail (printf "image %s: set an explicit, immutable tag or digest (\"latest\" is not allowed)" .image.repository) }}
{{- end }}
{{- printf "%s:%s" .image.repository $tag }}
{{- end }}
{{- end }}

{{/* Container securityContext with the image's numeric user. */}}
{{- define "fleet-dvir.containerSecurityContext" -}}
{{- $sc := deepCopy .ctx.Values.containerSecurityContext }}
{{- $_ := set $sc "runAsNonRoot" true }}
{{- $_ := set $sc "runAsUser" (int .uid) }}
{{- $_ := set $sc "runAsGroup" (int .gid) }}
{{- if hasKey . "readOnlyRootFilesystem" }}
{{- $_ := set $sc "readOnlyRootFilesystem" .readOnlyRootFilesystem }}
{{- end }}
{{- toYaml $sc }}
{{- end }}

{{/* Hook events for the migration Job (see values.yaml migrations.hookEvents). */}}
{{- define "fleet-dvir.migrationHookEvents" -}}
{{- if .Values.migrations.hookEvents }}
{{- .Values.migrations.hookEvents }}
{{- else if .Values.postgresql.enabled }}
{{- "post-install,pre-upgrade" }}
{{- else }}
{{- "pre-install,pre-upgrade" }}
{{- end }}
{{- end }}

{{/* Env vars every API-image container needs. */}}
{{- define "fleet-dvir.databaseEnv" -}}
- name: DATABASE_URL
  valueFrom:
    secretKeyRef:
      name: {{ include "fleet-dvir.secretName" . }}
      key: DATABASE_URL
{{- end }}

{{/* Fail early on combinations that can't work. */}}
{{- define "fleet-dvir.validate" -}}
{{- if and (not .Values.postgresql.enabled) (not .Values.secrets.existingSecret) }}
{{- fail "postgresql.enabled=false needs secrets.existingSecret with DATABASE_URL and JWT_SECRET (connection strings never go in values files)" }}
{{- end }}
{{- if and (not .Values.postgresql.enabled) .Values.networkPolicy.enabled (not .Values.externalDatabase.cidr) }}
{{- fail "postgresql.enabled=false with networkPolicy.enabled needs externalDatabase.cidr so the API may reach the database" }}
{{- end }}
{{- if and .Values.secrets.jwtSecret (lt (len .Values.secrets.jwtSecret) 32) }}
{{- fail "secrets.jwtSecret must be at least 32 characters" }}
{{- end }}
{{- if and (not .Values.postgresql.enabled) .Values.networkPolicy.enabled (hasSuffix "/0" (trim .Values.externalDatabase.cidr)) }}
{{- fail "externalDatabase.cidr must restrict database egress" }}
{{- end }}
{{- if and .Values.ingress.tls.enabled (not .Values.ingress.tls.secretName) }}
{{- fail "ingress.tls.enabled needs ingress.tls.secretName" }}
{{- end }}
{{- end }}

{{/* NetworkPolicy egress rules shared by several policies. */}}
{{- define "fleet-dvir.np.dnsEgress" -}}
- to:
    - namespaceSelector:
        matchLabels:
          kubernetes.io/metadata.name: {{ .Values.networkPolicy.dns.namespace }}
      podSelector:
        matchLabels:
          {{- toYaml .Values.networkPolicy.dns.podLabels | nindent 10 }}
  ports:
    - protocol: UDP
      port: 53
    - protocol: TCP
      port: 53
{{- end }}
{{- define "fleet-dvir.np.databaseEgress" -}}
{{- if .Values.postgresql.enabled -}}
- to:
    - podSelector:
        matchLabels:
          {{- include "fleet-dvir.componentSelectorLabels" (dict "ctx" . "component" "database") | nindent 10 }}
  ports:
    - protocol: TCP
      port: {{ .Values.postgresql.port }}
{{- else -}}
- to:
    - ipBlock:
        cidr: {{ .Values.externalDatabase.cidr }}
  ports:
    - protocol: TCP
      port: {{ .Values.externalDatabase.port }}
{{- end }}
{{- end }}
