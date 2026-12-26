{{/* Short name of the chart. */}}
{{- define "careerpilot.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Fully qualified name: the release name, with the chart name appended unless it is already part of it. */}}
{{- define "careerpilot.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "careerpilot.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
app.kubernetes.io/name: {{ include "careerpilot.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: careerpilot
{{- end -}}

{{- define "careerpilot.selectorLabels" -}}
app.kubernetes.io/name: {{ include "careerpilot.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{/* Image reference. Usage: include "careerpilot.image" (list . "api") */}}
{{- define "careerpilot.image" -}}
{{- $root := index . 0 -}}
{{- $name := index . 1 -}}
{{- printf "%s/careerpilot-%s:%s" $root.Values.image.registry $name (default $root.Chart.AppVersion $root.Values.image.tag) -}}
{{- end -}}

{{/* Name of the document store claim. */}}
{{- define "careerpilot.dataClaim" -}}
{{- default (printf "%s-data" (include "careerpilot.fullname" .)) .Values.persistence.existingClaim -}}
{{- end -}}

{{/* Pod security context of the application pods (uid 10001 is the user baked into the images). */}}
{{- define "careerpilot.podSecurity" -}}
runAsNonRoot: true
runAsUser: 10001
runAsGroup: 10001
fsGroup: 10001
fsGroupChangePolicy: OnRootMismatch
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{- define "careerpilot.containerSecurity" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities:
  drop: ["ALL"]
{{- end -}}

{{/* With a ReadWriteOnce document store every pod that mounts it has to be scheduled on the same node. */}}
{{- define "careerpilot.dataAffinity" -}}
{{- if eq .Values.persistence.accessMode "ReadWriteOnce" -}}
affinity:
  podAffinity:
    requiredDuringSchedulingIgnoredDuringExecution:
      - topologyKey: kubernetes.io/hostname
        labelSelector:
          matchLabels:
            careerpilot.io/data-volume: {{ .Release.Name | quote }}
{{- end -}}
{{- end -}}

{{/* Environment of the API, the worker and the migration job: connection settings and the master key. */}}
{{- define "careerpilot.appEnv" -}}
- name: CP_MASTER_KEY
  valueFrom:
    secretKeyRef:
      name: {{ .Values.secrets.existingSecret }}
      key: master-key
- name: CP_BOOTSTRAP_TOKEN
  valueFrom:
    secretKeyRef:
      name: {{ .Values.secrets.existingSecret }}
      key: bootstrap-token
      optional: true
{{- if .Values.postgres.enabled }}
- name: POSTGRES_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ .Values.secrets.existingSecret }}
      key: postgres-password
- name: CP_DATABASE_URL
  value: postgresql+asyncpg://careerpilot:$(POSTGRES_PASSWORD)@{{ include "careerpilot.fullname" . }}-postgres:5432/careerpilot
{{- else }}
- name: CP_DATABASE_URL
  valueFrom:
    secretKeyRef:
      name: {{ .Values.secrets.existingSecret }}
      key: {{ .Values.externalDatabase.urlSecretKey }}
{{- end }}
{{- if .Values.redis.enabled }}
- name: REDIS_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ .Values.secrets.existingSecret }}
      key: redis-password
- name: CP_REDIS_URL
  value: redis://:$(REDIS_PASSWORD)@{{ include "careerpilot.fullname" . }}-redis:6379/0
{{- else }}
- name: CP_REDIS_URL
  valueFrom:
    secretKeyRef:
      name: {{ .Values.secrets.existingSecret }}
      key: {{ .Values.externalRedis.urlSecretKey }}
{{- end }}
{{- end -}}

{{- define "careerpilot.appEnvFrom" -}}
- configMapRef:
    name: {{ include "careerpilot.fullname" . }}-config
{{- if .Values.secrets.appSecrets }}
- secretRef:
    name: {{ .Values.secrets.appSecrets }}
{{- end }}
{{- end -}}

{{/* Init container shared by the API and the worker: start only once the schema is at head. */}}
{{- define "careerpilot.waitForMigrations" -}}
- name: wait-for-migrations
  image: {{ include "careerpilot.image" (list . "api") | quote }}
  imagePullPolicy: {{ .Values.image.pullPolicy }}
  command: ["sh", "-c"]
  args:
    - until python -m alembic current 2>/dev/null | grep -q "(head)"; do echo "waiting for the migration job"; sleep 5; done
  env:
    {{- include "careerpilot.appEnv" . | nindent 4 }}
  envFrom:
    {{- include "careerpilot.appEnvFrom" . | nindent 4 }}
  resources:
    requests: {cpu: 50m, memory: 192Mi}
    limits: {cpu: 500m, memory: 512Mi}
  securityContext:
    {{- include "careerpilot.containerSecurity" . | nindent 4 }}
  volumeMounts:
    - name: tmp
      mountPath: /tmp
{{- end -}}

{{/*
Refuse to render a stack that cannot work: with the default-deny policies a managed database or Redis is
reachable only through the address ranges named in the values.
*/}}
{{- define "careerpilot.validateExternalServices" -}}
{{- if .Values.networkPolicy.enabled -}}
{{- if and (not .Values.postgres.enabled) (not .Values.externalDatabase.cidrs) -}}
{{- fail "postgres.enabled=false with networkPolicy.enabled=true needs externalDatabase.cidrs (the address range your managed database listens on). Without it the network policies leave the API, the worker, the migration job and the backup job unable to reach the database. Set externalDatabase.cidrs, or networkPolicy.enabled=false." -}}
{{- end -}}
{{- if and (not .Values.redis.enabled) (not .Values.externalRedis.cidrs) -}}
{{- fail "redis.enabled=false with networkPolicy.enabled=true needs externalRedis.cidrs (the address range your managed Redis listens on). Without it the network policies leave the API and the worker unable to reach Redis. Set externalRedis.cidrs, or networkPolicy.enabled=false." -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/* Egress to a managed database outside the chart (nothing when PostgreSQL runs in the cluster). */}}
{{- define "careerpilot.externalDatabaseEgress" -}}
{{- if not .Values.postgres.enabled -}}
- to:
    {{- range .Values.externalDatabase.cidrs }}
    - ipBlock:
        cidr: {{ . | quote }}
    {{- end }}
  ports:
    - protocol: TCP
      port: {{ .Values.externalDatabase.port }}
{{- end -}}
{{- end -}}

{{/* Egress to a managed Redis outside the chart (nothing when Redis runs in the cluster). */}}
{{- define "careerpilot.externalRedisEgress" -}}
{{- if not .Values.redis.enabled -}}
- to:
    {{- range .Values.externalRedis.cidrs }}
    - ipBlock:
        cidr: {{ . | quote }}
    {{- end }}
  ports:
    - protocol: TCP
      port: {{ .Values.externalRedis.port }}
{{- end -}}
{{- end -}}

{{/* Egress to one component of this release. Usage: include "careerpilot.componentEgress" (list . "postgres" 5432) */}}
{{- define "careerpilot.componentEgress" -}}
- to:
    - podSelector:
        matchLabels:
          {{- include "careerpilot.selectorLabels" (index . 0) | nindent 10 }}
          app.kubernetes.io/component: {{ index . 1 }}
  ports:
    - protocol: TCP
      port: {{ index . 2 }}
{{- end -}}

{{/* Egress rules shared by the API and the worker: one rule per destination, nothing wider. */}}
{{- define "careerpilot.appEgress" -}}
{{- if .Values.postgres.enabled }}
{{ include "careerpilot.componentEgress" (list . "postgres" 5432) }}
{{- else }}
{{ include "careerpilot.externalDatabaseEgress" . }}
{{- end }}
{{- if .Values.redis.enabled }}
{{ include "careerpilot.componentEgress" (list . "redis" 6379) }}
{{- else }}
{{ include "careerpilot.externalRedisEgress" . }}
{{- end }}
{{- if .Values.converter.enabled }}
{{ include "careerpilot.componentEgress" (list . "converter" 4105) }}
{{- end }}
- to:
    - namespaceSelector:
        matchLabels:
          kubernetes.io/metadata.name: {{ .Values.networkPolicy.temporalNamespace }}
  ports:
    - protocol: TCP
      port: 7233
# public addresses only: private, link-local (cloud metadata), carrier-grade NAT and loopback ranges are excluded
- to:
    - ipBlock:
        cidr: 0.0.0.0/0
        except:
          - 10.0.0.0/8
          - 172.16.0.0/12
          - 192.168.0.0/16
          - 169.254.0.0/16
          - 100.64.0.0/10
          - 127.0.0.0/8
  ports:
    {{- range .Values.networkPolicy.internetPorts }}
    - protocol: TCP
      port: {{ . }}
    {{- end }}
{{- end -}}
