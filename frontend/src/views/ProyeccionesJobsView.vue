<script setup>
import { ref, computed, inject } from 'vue'
import axios from 'axios'
import { useEtlPolling, statusMeta, formatDate } from '@/composables/useEtlPolling'

const toast = inject('toast', () => {})

const jobs = ref([])
const search = ref('')
const statusFilter = ref('')

const { kpis, countdown, pollError, pollNow } = useEtlPolling({
  pageType: 'proyecciones',
  jobsApi: '/api/proyecciones/jobs',
  onJobsUpdate: (data) => {
    jobs.value = data
  },
})

const kpiCards = computed(() => [
  { key: 'queued', value: kpis.value.queued, label: 'En Cola', color: 'text-secondary', icon: 'fas fa-clock' },
  { key: 'running', value: kpis.value.running, label: 'Ejecutando', color: 'text-primary', icon: 'fas fa-spinner fa-spin' },
  { key: 'success', value: kpis.value.success, label: 'Exitosos (7d)', color: 'text-success', icon: 'fas fa-circle-check' },
  { key: 'failed', value: kpis.value.failed, label: 'Fallidos (7d)', color: 'text-danger', icon: 'fas fa-circle-xmark' },
])

const filteredJobs = computed(() => {
  // El flujo de proyecciones es una secuencia: se respeta flow_step (que
  // define el backend en PROYECCIONES_JOB_ORDER), no el orden alfabetico.
  let data = [...jobs.value].sort((a, b) => (a.flow_step || 99) - (b.flow_step || 99))
  if (statusFilter.value) {
    if (statusFilter.value === 'dependency_ready') {
      data = data.filter((job) => (job.dependency_status || 'none') === 'ready')
    } else if (statusFilter.value === 'dependency_missing') {
      data = data.filter((job) => (job.dependency_status || 'none') === 'missing')
    } else {
      data = data.filter((job) => (job.last_status || '') === statusFilter.value)
    }
  }
  if (search.value.trim()) {
    const q = search.value.toLowerCase()
    data = data.filter((job) => {
      return [job.job_id, job.name, job.description]
        .filter(Boolean)
        .some((value) => String(value).toLowerCase().includes(q))
    })
  }
  return data
})

const showModal = ref(false)
const modalJob = ref(null)
const modalParams = ref({})
const running = ref({})

// Agregar aqui definiciones de parametros a medida que se sumen mas jobs
// de proyecciones con supports_params=true a este modulo.
const PARAM_DEFINITIONS = {
  tipo: { label: 'Tipo de carga al sistema de cultivo', type: 'select', options: ['AJUSTE', 'INICIAL'] },
  enviar_email: { label: 'Enviar correo', type: 'checkbox' },
}

function formatArrayValue(key, value) {
  if (!Array.isArray(value)) return value ?? ''
  return value.join(', ')
}

function parseArrayValue(rawValue, defaultValue) {
  const text = String(rawValue ?? '').trim()
  if (!text) return []
  const sample = Array.isArray(defaultValue) && defaultValue.length ? defaultValue[0] : ''
  const cleaned = text.split(',').map((value) => value.trim()).filter(Boolean)
  if (typeof sample === 'number') {
    return cleaned.map((value) => parseInt(value, 10)).filter((value) => !Number.isNaN(value))
  }
  return cleaned
}

function getStatus(status) {
  return statusMeta(status || '')
}

function dependencyBadgeClass(job) {
  const status = job?.dependency_status || 'none'
  if (status === 'ready') return 'text-bg-success'
  if (status === 'missing') return 'text-bg-warning'
  return 'text-bg-secondary'
}

function dependencyLabel(job) {
  const total = Number(job?.dependencies_total || 0)
  const ready = Number(job?.dependencies_ready || 0)
  if (!total) return 'Sin previos'
  return `${ready}/${total} previos listos`
}

function dependencyTooltip(job) {
  const missing = job?.missing_dependencies || []
  if (!missing.length) return ''
  return missing.map((dep) => `${dep.job_id} (${dep.last_status || 'sin ejecucion'})`).join(', ')
}

async function openModal(job) {
  modalJob.value = job
  modalParams.value = {}
  try {
    const { data } = await axios.get(`/api/etl/jobs/${job.job_id}/last-params`)
    const last = data.params || {}
    const defaults = job.default_params || {}
    const combined = {}
    for (const key of Object.keys(defaults)) {
      const value = last[key] ?? defaults[key]
      combined[key] = formatArrayValue(key, value)
    }
    modalParams.value = combined
  } catch {
    const defaults = job.default_params || {}
    for (const key of Object.keys(defaults)) {
      modalParams.value[key] = formatArrayValue(key, defaults[key])
    }
  }
  showModal.value = true
}

function datesInOrder(params) {
  if (!params?.fecha_inicio || !params?.fecha_fin) return true
  return new Date(params.fecha_inicio) <= new Date(params.fecha_fin)
}

async function confirmRun() {
  const job = modalJob.value
  if (!job) return
  const payload = buildPayload(job)
  if (!datesInOrder(payload.params)) {
    toast('La fecha de inicio no puede ser mayor que la fecha fin.', 'danger')
    return
  }
  showModal.value = false
  await runJob(job.job_id, payload)
}

function buildPayload(job, rawParams = modalParams.value) {
  const params = {}
  for (const [key, rawVal] of Object.entries(rawParams)) {
    const def = PARAM_DEFINITIONS[key]
    if (def?.type === 'checkbox') {
      params[key] = rawVal === true || rawVal === 'true'
      continue
    }
    const value = String(rawVal).trim()
    if (!value) continue
    if (def?.type === 'number') {
      params[key] = parseInt(value, 10) || null
    } else {
      const defaultVal = (job.default_params || {})[key]
      if (Array.isArray(defaultVal)) {
        params[key] = parseArrayValue(value, defaultVal)
      } else {
        params[key] = value
      }
    }
  }
  return { params }
}

async function runJob(jobId, payload = { params: {} }) {
  running.value[jobId] = true
  try {
    const { data } = await axios.post(`/api/etl/jobs/${jobId}/run`, payload)
    toast(`Job ${jobId} enviado a la cola (run #${data.run_id}).`, 'info')
    pollNow()
  } catch (err) {
    const msg = err.response?.data?.detail || 'Error al encolar el job.'
    toast(msg, 'danger')
  } finally {
    running.value[jobId] = false
  }
}

function isActive(job) {
  return job.last_status === 'running' || job.last_status === 'queued' || running.value[job.job_id]
}

// ── Flujo completo: todos los pasos en orden, cada uno arranca solo si el
// anterior termino bien (lo coordina el backend en /api/proyecciones/flow/run).
const flowJobs = computed(() => [...jobs.value]
  .filter((job) => job.flow_step)
  .sort((a, b) => a.flow_step - b.flow_step))
const flowActive = computed(() => flowJobs.value.some((job) => isActive(job)))
const showFlowModal = ref(false)
const flowParams = ref({})
const flowStarting = ref(false)

async function openFlowModal() {
  const combined = {}
  await Promise.all(flowJobs.value.map(async (job) => {
    const defaults = job.default_params || {}
    let last = {}
    try {
      const { data } = await axios.get(`/api/etl/jobs/${job.job_id}/last-params`)
      last = data.params || {}
    } catch {
      last = {}
    }
    const values = {}
    for (const key of Object.keys(defaults)) {
      values[key] = formatArrayValue(key, last[key] ?? defaults[key])
    }
    combined[job.job_id] = values
  }))
  flowParams.value = combined
  showFlowModal.value = true
}

async function confirmFlow() {
  const paramsByJob = {}
  for (const job of flowJobs.value) {
    paramsByJob[job.job_id] = buildPayload(job, flowParams.value[job.job_id] || {}).params
  }
  showFlowModal.value = false
  flowStarting.value = true
  try {
    const { data } = await axios.post('/api/proyecciones/flow/run', { params_by_job: paramsByJob })
    toast(`Flujo iniciado (run #${data.run_id}). Cada paso arranca cuando el anterior termina bien.`, 'info')
    pollNow()
  } catch (err) {
    const msg = err.response?.data?.detail || 'Error al iniciar el flujo.'
    toast(msg, 'danger')
  } finally {
    flowStarting.value = false
  }
}

const cancelling = ref({})

async function cancelRun(job) {
  if (!job.last_run_id) return
  cancelling.value[job.job_id] = true
  try {
    const { data } = await axios.post(`/api/etl/runs/${job.last_run_id}/cancel`)
    toast(data.message || 'Ejecución cancelada.', 'warning')
    pollNow()
  } catch (err) {
    const msg = err.response?.data?.detail || 'No se pudo cancelar la ejecución.'
    toast(msg, 'danger')
  } finally {
    cancelling.value[job.job_id] = false
  }
}
</script>

<template>
  <section class="mt-4 space-y-4">
    <div class="d-flex justify-content-between align-items-center flex-wrap gap-2 mb-3">
      <h4 class="mb-0"><i class="fas fa-chart-area me-2"></i>Proyecciones</h4>
      <div class="d-flex gap-2">
        <button
          class="btn btn-success btn-sm"
          :disabled="flowStarting || flowActive || !flowJobs.length"
          :title="flowActive ? 'Hay un paso del flujo en curso' : 'Ejecuta todos los pasos en orden'"
          @click="openFlowModal"
        >
          <span v-if="flowStarting" class="spinner-border spinner-border-sm me-1"></span>
          <i v-else class="fas fa-forward me-1"></i>Ejecutar flujo
        </button>
        <button class="btn btn-outline-secondary btn-sm" @click="pollNow">
          <i class="fas fa-rotate me-1"></i>Actualizar ahora
        </button>
        <RouterLink to="/etl/runs" class="btn btn-outline-secondary btn-sm">
          <i class="fas fa-clock-rotate-left me-1"></i>Ver historial
        </RouterLink>
      </div>
    </div>

    <div v-if="pollError" class="alert alert-warning py-2 small d-flex align-items-center gap-2">
      <i class="fas fa-triangle-exclamation"></i>
      Conexión inestable con el servidor: {{ pollError }}. Los datos en pantalla pueden estar desactualizados.
    </div>

    <div class="row g-3 mb-4">
      <div class="col-6 col-md-3" v-for="kpi in kpiCards" :key="kpi.key">
        <div class="card kpi-card border-0 shadow-sm h-100" :class="'kpi-' + kpi.key + (kpi.key === 'running' && kpis.running > 0 ? ' kpi-active' : '')">
          <div class="card-body text-center py-3">
            <div class="kpi-value" :class="kpi.color">{{ kpi.value }}</div>
            <div class="kpi-label text-muted"><i :class="kpi.icon" class="me-1"></i>{{ kpi.label }}</div>
          </div>
        </div>
      </div>
    </div>

    <div class="card border-0 shadow-sm">
      <div class="card-header bg-light border-bottom d-flex justify-content-between align-items-center">
        <strong>Jobs de proyecciones</strong>
        <span class="badge bg-secondary">
          <i class="fas fa-satellite-dish me-1"></i>{{ countdown }}s
        </span>
      </div>

      <div class="px-5 py-3 border-bottom border-slate-200 d-flex gap-2 flex-wrap">
        <input v-model="search" class="form-control form-control-sm" placeholder="Buscar job..." style="max-width: 260px">
        <select v-model="statusFilter" class="form-select form-select-sm" style="max-width: 180px">
          <option value="">Todos los estados</option>
          <option value="queued">queued</option>
          <option value="running">running</option>
          <option value="success">success</option>
          <option value="failed">failed</option>
          <option value="cancelado">cancelado</option>
          <option value="dependency_ready">previos listos</option>
          <option value="dependency_missing">faltan previos</option>
        </select>
      </div>

      <div class="card-body p-0">
        <div class="table-responsive">
          <table class="table table-hover mb-0">
            <thead class="table-light">
              <tr>
                <th>Job</th>
                <th>Descripción</th>
                <th>Último estado</th>
                <th>Última ejecución</th>
                <th>Previos</th>
                <th class="text-end">Acción</th>
              </tr>
            </thead>
            <tbody>
              <tr v-if="!filteredJobs.length">
                <td colspan="6" class="text-center text-muted py-3">Sin resultados</td>
              </tr>
              <tr v-for="job in filteredJobs" :key="job.job_id">
                <td>
                  <span v-if="job.flow_step" class="badge text-bg-primary mb-1">Paso {{ job.flow_step }}</span>
                  <br v-if="job.flow_step">
                  <code>{{ job.job_id }}</code><br>
                  <strong>{{ job.name }}</strong>
                </td>
                <td class="small" style="max-width: 520px">
                  <div class="text-muted">{{ job.description }}</div>
                  <div v-if="(job.manual_before || []).length" class="mt-2">
                    <span class="fw-semibold text-warning-emphasis">
                      <i class="fas fa-hand me-1"></i>Antes de ejecutar
                    </span>
                    <ul class="mb-0 ps-3 text-muted">
                      <li v-for="(step, i) in job.manual_before" :key="`b-${i}`">{{ step }}</li>
                    </ul>
                  </div>
                  <div v-if="(job.manual_after || []).length" class="mt-2">
                    <span class="fw-semibold text-success-emphasis">
                      <i class="fas fa-arrow-right me-1"></i>Despues de ejecutar
                    </span>
                    <ul class="mb-0 ps-3 text-muted">
                      <li v-for="(step, i) in job.manual_after" :key="`a-${i}`">{{ step }}</li>
                    </ul>
                  </div>
                </td>
                <td>
                  <span class="badge" :class="getStatus(job.last_status).tone">
                    <span v-if="getStatus(job.last_status).loading" class="spinner-grow spinner-grow-sm me-1" role="status"></span>
                    <i v-else :class="getStatus(job.last_status).icon" class="me-1"></i>
                    {{ getStatus(job.last_status).label }}
                  </span>
                  <div v-if="job.last_error_message" class="small text-danger text-break mt-1" style="max-width: 22rem">
                    {{ job.last_error_message }}
                  </div>
                </td>
                <td class="text-muted small">{{ formatDate(job.last_started_at) }}</td>
                <td>
                  <span
                    class="badge"
                    :class="dependencyBadgeClass(job)"
                    :title="dependencyTooltip(job)"
                  >
                    {{ dependencyLabel(job) }}
                  </span>
                  <div v-if="job.dependency_note" class="small text-muted mt-1">{{ job.dependency_note }}</div>
                </td>
                <td class="text-end">
                  <button
                    v-if="isActive(job) && job.last_run_id"
                    class="btn btn-sm btn-outline-danger me-1"
                    :disabled="cancelling[job.job_id]"
                    @click="cancelRun(job)"
                  >
                    <span v-if="cancelling[job.job_id]" class="spinner-border spinner-border-sm me-1"></span>
                    <i v-else class="fas fa-ban me-1"></i>
                    Cancelar
                  </button>
                  <button class="btn btn-sm btn-primary" :disabled="isActive(job)" @click="openModal(job)">
                    <span v-if="running[job.job_id]" class="spinner-border spinner-border-sm me-1"></span>
                    <i v-else class="fas fa-play me-1"></i>
                    {{ running[job.job_id] ? 'En cola…' : 'Ejecutar' }}
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </section>

  <div v-if="showModal" class="modal" style="background:rgba(2,6,23,.45)">
    <div class="modal-dialog modal-dialog-centered">
      <div class="modal-content">
        <div class="modal-header">
          <h5 class="modal-title">Ejecutar job con parámetros</h5>
          <button type="button" class="btn-close" @click="showModal = false"></button>
        </div>
        <div class="modal-body">
          <p class="text-muted small mb-3">Job: <strong>{{ modalJob?.name }}</strong> — <code>{{ modalJob?.job_id }}</code></p>

          <div
            v-if="(modalJob?.missing_dependencies || []).length"
            class="alert alert-warning py-2 small"
          >
            Faltan jobs previos: {{ modalJob.missing_dependencies.map((dep) => dep.job_id).join(', ') }}.
            Puedes ejecutar de todas formas, pero el resultado puede ser incompleto o fallar.
          </div>

          <div
            v-if="(modalJob?.manual_before || []).length"
            class="alert alert-warning py-2 small"
          >
            <strong>Antes de ejecutar este paso:</strong>
            <ul class="mb-0 ps-3">
              <li v-for="(step, i) in modalJob.manual_before" :key="`mb-${i}`">{{ step }}</li>
            </ul>
          </div>

          <div v-if="modalJob && Object.keys(modalJob.default_params || {}).length === 0" class="text-muted small">
            Este job no requiere parámetros.
          </div>

          <div v-for="(defVal, key) in modalJob?.default_params" :key="key" class="mb-3">
            <label class="form-label">{{ PARAM_DEFINITIONS[key]?.label || key.replace(/_/g, ' ') }}</label>
            <div v-if="PARAM_DEFINITIONS[key]?.type === 'checkbox'" class="form-check">
              <input
                v-model="modalParams[key]"
                type="checkbox"
                class="form-check-input"
                :id="`param-${key}`"
              >
              <label class="form-check-label small" :for="`param-${key}`">
                {{ PARAM_DEFINITIONS[key]?.label || 'Enviar correo' }} al finalizar
              </label>
            </div>
            <select
              v-else-if="PARAM_DEFINITIONS[key]?.type === 'select'"
              v-model="modalParams[key]"
              class="form-select"
            >
              <option v-for="opt in PARAM_DEFINITIONS[key].options" :key="opt" :value="opt">{{ opt }}</option>
            </select>
            <input
              v-else
              v-model="modalParams[key]"
              :type="PARAM_DEFINITIONS[key]?.type || 'text'"
              :placeholder="PARAM_DEFINITIONS[key]?.placeholder || ''"
              class="form-control"
              autocomplete="off"
            >
            <div class="form-text">Defecto: {{ Array.isArray(defVal) ? defVal.join(', ') : defVal }}</div>
          </div>

          <div class="form-text mt-2">Opcional: si se deja vacío usa la configuración por defecto del job.</div>
        </div>
        <div class="modal-footer">
          <button class="btn btn-outline-secondary" @click="showModal = false">Cancelar</button>
          <button class="btn btn-primary" @click="confirmRun">
            <i class="fas fa-play me-1"></i>Ejecutar
          </button>
        </div>
      </div>
    </div>
  </div>

  <div v-if="showFlowModal" class="modal" style="background:rgba(2,6,23,.45)">
    <div class="modal-dialog modal-dialog-centered modal-lg">
      <div class="modal-content">
        <div class="modal-header">
          <h5 class="modal-title">Ejecutar flujo de proyecciones</h5>
          <button type="button" class="btn-close" @click="showFlowModal = false"></button>
        </div>
        <div class="modal-body">
          <p class="text-muted small mb-3">
            Se ejecutan los {{ flowJobs.length }} pasos en orden. Cada paso arranca solo cuando el anterior
            termina bien; si uno falla o se cancela, el flujo se detiene.
          </p>

          <div v-for="job in flowJobs" :key="job.job_id" class="border rounded p-3 mb-3">
            <div class="mb-2">
              <span class="badge text-bg-primary me-2">Paso {{ job.flow_step }}</span>
              <strong>{{ job.name }}</strong> — <code>{{ job.job_id }}</code>
            </div>

            <div v-if="(job.manual_before || []).length" class="alert alert-warning py-2 small">
              <strong>Antes de ejecutar este paso:</strong>
              <ul class="mb-0 ps-3">
                <li v-for="(step, i) in job.manual_before" :key="`fb-${job.job_id}-${i}`">{{ step }}</li>
              </ul>
            </div>

            <div v-if="Object.keys(job.default_params || {}).length === 0" class="text-muted small">
              Este paso no requiere parámetros.
            </div>

            <div v-for="(defVal, key) in job.default_params" :key="key" class="mb-2">
              <label class="form-label small mb-1">{{ PARAM_DEFINITIONS[key]?.label || key.replace(/_/g, ' ') }}</label>
              <div v-if="PARAM_DEFINITIONS[key]?.type === 'checkbox'" class="form-check">
                <input
                  v-model="flowParams[job.job_id][key]"
                  type="checkbox"
                  class="form-check-input"
                  :id="`flow-${job.job_id}-${key}`"
                >
                <label class="form-check-label small" :for="`flow-${job.job_id}-${key}`">
                  {{ PARAM_DEFINITIONS[key]?.label || 'Enviar correo' }} al finalizar
                </label>
              </div>
              <select
                v-else-if="PARAM_DEFINITIONS[key]?.type === 'select'"
                v-model="flowParams[job.job_id][key]"
                class="form-select form-select-sm"
              >
                <option v-for="opt in PARAM_DEFINITIONS[key].options" :key="opt" :value="opt">{{ opt }}</option>
              </select>
              <input
                v-else
                v-model="flowParams[job.job_id][key]"
                :type="PARAM_DEFINITIONS[key]?.type || 'text'"
                class="form-control form-control-sm"
                autocomplete="off"
              >
              <div class="form-text">Defecto: {{ Array.isArray(defVal) ? defVal.join(', ') : defVal }}</div>
            </div>
          </div>
        </div>
        <div class="modal-footer">
          <button class="btn btn-outline-secondary" @click="showFlowModal = false">Cancelar</button>
          <button class="btn btn-success" @click="confirmFlow">
            <i class="fas fa-forward me-1"></i>Ejecutar flujo
          </button>
        </div>
      </div>
    </div>
  </div>
</template>
