{{- define "automonetize.podSecurity" -}}
runAsNonRoot: true
runAsUser: 10001
runAsGroup: 10001
seccompProfile:
  type: RuntimeDefault
{{- end -}}
{{- define "automonetize.containerSecurity" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities:
  drop: ["ALL"]
{{- end -}}
{{- define "automonetize.dbEnv" -}}
- name: DATABASE_URL
  valueFrom:
    secretKeyRef:
      name: {{ .Values.existingSecret | quote }}
      key: DATABASE_URL
- name: PYTHONDONTWRITEBYTECODE
  value: "1"
{{- end -}}

{{- define "automonetize.architecture" -}}
{{- if .Values.architecture }}
{{- if not (has .Values.architecture (list "amd64" "arm64")) }}
{{- fail "architecture must be amd64 or arm64" }}
{{- end }}
nodeSelector:
  kubernetes.io/arch: {{ .Values.architecture | quote }}
{{- end }}
{{- end -}}

{{- define "automonetize.customerIdentity" -}}
{{- if eq .Values.customer.existingSecret .Values.existingSecret }}
{{- fail "customer must use a separate restricted database Secret" }}
{{- end }}
- name: CUSTOMER_JWT_ISSUER
  value: {{ required "customer.issuer required" .Values.customer.issuer | quote }}
- name: CUSTOMER_JWT_AUDIENCE
  value: {{ required "customer.audience required" .Values.customer.audience | quote }}
- name: CUSTOMER_JWT_PUBLIC_KEY_FILE
  value: "/etc/ams/identity/public.pem"
{{- end -}}
