{{- define "sda.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "sda.fullname" -}}
{{- printf "%s-%s" .Release.Name (include "sda.name" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "sda.labels" -}}
app.kubernetes.io/name: {{ include "sda.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "sda.selectorLabels" -}}
app.kubernetes.io/name: {{ include "sda.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}