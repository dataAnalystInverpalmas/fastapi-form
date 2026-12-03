<script setup>
import { computed, inject, ref } from 'vue'
import axios from 'axios'
import { useFileDownload } from '@/composables/useFileDownload'

const toast = inject('toast', () => {})
const { downloading, download, error: downloadError } = useFileDownload()

// ---------------------------------------------------------------- archivo
const ruta = ref(String(import.meta.env.VITE_DEFAULT_DBF_PATH || '\\\\172.10.18.2\\produc\\LD_BCULT\\hijos2026.dbf'))
const schema = ref(null)        // { fields: [{name,type}], total_records }
const loadingSchema = ref(false)
const error = ref(null)
const loadedRuta = ref('')

const fields = computed(() => schema.value?.fields || [])
const kindOf = name => fields.value.find(f => f.name === name)?.type || 'text'
const numericFields = computed(() => fields.value.filter(f => f.type === 'number'))

const TYPE_ICON = { number: 'fa-hashtag', date: 'fa-calendar', datetime: 'fa-clock', bool: 'fa-toggle-on', text: 'fa-font' }

async function cargarArchivo() {
  if (!ruta.value.trim()) return
  loadingSchema.value = true
  error.value = null
  try {
    const { data } = await axios.get('/api/explorar/schema', { params: { ruta: ruta.value.trim() } })
    const changed = loadedRuta.value !== ruta.value.trim()
    schema.value = data
    loadedRuta.value = ruta.value.trim()
    if (changed) resetConsulta()
    await ejecutar()
  } catch (err) {
    error.value = err.response?.data?.detail || err.message || 'No se pudo leer el archivo.'
  } finally {
    loadingSchema.value = false
  }
}

// ---------------------------------------------------------------- constructor
const tab = ref('builder')
const filters = ref([])
const groupBy = ref([])
const metrics = ref([])
const columns = ref([])
const orderBy = ref({ column: '', dir: 'desc' })
const limit = ref(1000)
const sql = ref('')

const OPS = {
  number: [['eq', '='], ['ne', '≠'], ['gt', '>'], ['gte', '≥'], ['lt', '<'], ['lte', '≤'], ['between', 'entre'], ['in', 'en lista'], ['not_in', 'no en lista'], ['is_null', 'vacío'], ['not_null', 'no vacío']],
  date: [['eq', '='], ['ne', '≠'], ['gt', 'después de'], ['gte', 'desde'], ['lt', 'antes de'], ['lte', 'hasta'], ['between', 'entre'], ['is_null', 'vacío'], ['not_null', 'no vacío']],
  bool: [['eq', '='], ['is_null', 'vacío'], ['not_null', 'no vacío']],
  text: [['contains', 'contiene'], ['not_contains', 'no contiene'], ['eq', '='], ['ne', '≠'], ['starts', 'empieza por'], ['in', 'en lista'], ['not_in', 'no en lista'], ['is_null', 'vacío'], ['not_null', 'no vacío']],
}
const opsFor = col => OPS[kindOf(col) === 'datetime' ? 'date' : kindOf(col)] || OPS.text
const needsValue = op => !['is_null', 'not_null'].includes(op)
const inputType = col => (['date', 'datetime'].includes(kindOf(col)) ? 'date' : kindOf(col) === 'number' ? 'number' : 'text')

const FUNCS = [['sum', 'Suma'], ['avg', 'Promedio'], ['count', 'Conteo'], ['count_distinct', 'Conteo distintos'], ['min', 'Mínimo'], ['max', 'Máximo']]
const metricCols = func => (['sum', 'avg'].includes(func) ? numericFields.value : fields.value)
const metricAlias = m => (m.column ? `${m.func}_${m.column}` : 'conteo')

function addFilter() {
  const first = fields.value[0]?.name || ''
  filters.value.push({ column: first, op: opsFor(first)[0][0], value: '', value2: '' })
}
function onFilterColumn(f) {
  if (!opsFor(f.column).some(([op]) => op === f.op)) f.op = opsFor(f.column)[0][0]
  f.value = ''
  f.value2 = ''
}
function addMetric() {
  const col = numericFields.value[0]?.name
  metrics.value.push(col ? { func: 'sum', column: col } : { func: 'count', column: '' })
}
function onMetricFunc(m) {
  if (m.column && !metricCols(m.func).some(f => f.name === m.column)) m.column = metricCols(m.func)[0]?.name || ''
}
// Recibe el array (en la plantilla los refs ya llegan desenvueltos).
function toggle(list, name) {
  const i = list.indexOf(name)
  i >= 0 ? list.splice(i, 1) : list.push(name)
}

const aggregated = computed(() => groupBy.value.length > 0 || metrics.value.length > 0)
const outputColumns = computed(() =>
  aggregated.value ? [...groupBy.value, ...metrics.value.map(metricAlias)] : (columns.value.length ? columns.value : fields.value.map(f => f.name)),
)

function resetConsulta() {
  filters.value = []
  groupBy.value = []
  metrics.value = []
  columns.value = []
  orderBy.value = { column: '', dir: 'desc' }
  result.value = null
  sql.value = `SELECT *\nFROM t\nLIMIT 100`
}

function buildSpec() {
  return {
    filters: filters.value.map(f => ({
      column: f.column,
      op: f.op,
      value: f.op === 'between' ? [f.value, f.value2] : f.value,
    })),
    group_by: groupBy.value,
    metrics: metrics.value.map(m => ({ func: m.func, column: m.column || null })),
    columns: aggregated.value ? [] : columns.value,
    order_by: orderBy.value.column && outputColumns.value.includes(orderBy.value.column)
      ? [{ column: orderBy.value.column, dir: orderBy.value.dir }] : [],
  }
}

function requestBody() {
  return tab.value === 'sql'
    ? { ruta: loadedRuta.value, mode: 'sql', sql: sql.value, limit: limit.value }
    : { ruta: loadedRuta.value, mode: 'builder', spec: buildSpec(), limit: limit.value }
}

// ---------------------------------------------------------------- ejecución
const result = ref(null)
const running = ref(false)
const elapsed = ref(0)

async function ejecutar() {
  if (!schema.value) return
  running.value = true
  error.value = null
  const t0 = performance.now()
  try {
    const { data } = await axios.post('/api/explorar/consulta', requestBody())
    result.value = data
    elapsed.value = (performance.now() - t0) / 1000
    search.value = ''
    sortState.value = { col: -1, dir: 1 }
    page.value = 1
  } catch (err) {
    error.value = err.response?.data?.detail || err.message || 'Error al ejecutar la consulta.'
  } finally {
    running.value = false
  }
}

function abrirEnSql() {
  if (!result.value?.sql) return
  sql.value = result.value.sql
  tab.value = 'sql'
}

function insertarColumna(name) {
  const ident = /^[A-Za-z_][A-Za-z0-9_]*$/.test(name) ? name : `"${name.replaceAll('"', '""')}"`
  sql.value = `${sql.value}${sql.value && !/\s$/.test(sql.value) ? ' ' : ''}${ident}`
}

async function exportar() {
  await download('/api/explorar/exportar', requestBody(), 'consulta.xlsx')
  if (downloadError.value) error.value = downloadError.value
  else toast('Exportación lista.', 'success')
}

// ---------------------------------------------------------------- tabla
const search = ref('')
const pageSize = ref(25)
const page = ref(1)
const sortState = ref({ col: -1, dir: 1 })

const filteredRows = computed(() => {
  if (!result.value) return []
  let rows = result.value.rows
  const q = search.value.trim().toLowerCase()
  if (q) rows = rows.filter(r => r.some(v => String(v ?? '').toLowerCase().includes(q)))
  const { col, dir } = sortState.value
  if (col >= 0) {
    rows = [...rows].sort((a, b) => {
      const x = a[col], y = b[col]
      if (x === y) return 0
      if (x === null) return 1
      if (y === null) return -1
      return (typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y), 'es', { numeric: true })) * dir
    })
  }
  return rows
})
const totalPages = computed(() => Math.max(1, Math.ceil(filteredRows.value.length / pageSize.value)))
const pageRows = computed(() => filteredRows.value.slice((page.value - 1) * pageSize.value, page.value * pageSize.value))

function sortBy(i) {
  const s = sortState.value
  sortState.value = s.col === i ? (s.dir === 1 ? { col: i, dir: -1 } : { col: -1, dir: 1 }) : { col: i, dir: 1 }
}
const isNum = i => result.value?.column_types?.[i] === 'number'
const fmt = (v, i) => {
  if (v === null || v === undefined) return ''
  if (isNum(i) && typeof v === 'number') return v.toLocaleString('es-CO', { maximumFractionDigits: 4 })
  if (typeof v === 'boolean') return v ? 'Sí' : 'No'
  return v
}
const fmtInt = n => Number(n || 0).toLocaleString('es-CO')
</script>

<template>
  <section class="mt-6 space-y-6">
    <!-- Archivo -->
    <div class="card">
      <div class="card-header">
        <h5 class="text-base font-semibold text-slate-800 m-0"><i class="fas fa-file mr-2"></i>Archivo DBF</h5>
        <div v-if="schema" class="flex gap-2 flex-wrap">
          <span class="badge bg-info"><i class="fas fa-database"></i>{{ fmtInt(schema.total_records) }} registros</span>
          <span class="badge bg-secondary"><i class="fas fa-columns"></i>{{ fields.length }} columnas</span>
        </div>
      </div>
      <div class="card-body">
        <form class="flex flex-col md:flex-row gap-3 md:items-end" @submit.prevent="cargarArchivo">
          <div class="flex-1">
            <label for="ruta_archivo" class="form-label">Ruta del archivo</label>
            <input id="ruta_archivo" v-model="ruta" type="text" class="form-control" placeholder="\\172.10.18.2\produc\LD_BCULT\archivo.dbf" required>
          </div>
          <button type="submit" class="btn btn-primary" :disabled="loadingSchema">
            <span v-if="loadingSchema" class="spinner-border spinner-border-sm"></span>
            <i v-else class="fas fa-folder-open"></i>
            {{ loadingSchema ? 'Leyendo archivo…' : (schema && loadedRuta === ruta.trim() ? 'Recargar' : 'Cargar archivo') }}
          </button>
        </form>
        <p class="form-text">La consulta se ejecuta sobre el archivo completo. Las lecturas siguientes del mismo archivo son instantáneas mientras no cambie.</p>
      </div>
    </div>

    <!-- Error -->
    <div v-if="error" class="alert alert-danger flex items-start justify-between gap-3" role="alert">
      <span class="whitespace-pre-wrap"><i class="fas fa-exclamation-circle mr-2"></i>{{ error }}</span>
      <button class="text-rose-500 hover:text-rose-700 shrink-0" aria-label="Cerrar" @click="error = null"><i class="fas fa-times"></i></button>
    </div>

    <!-- Consulta -->
    <div v-if="schema" class="card">
      <div class="card-header !py-0 !items-end">
        <div class="flex gap-1" role="tablist">
          <button v-for="[id, label, icon] in [['builder', 'Constructor', 'fa-sliders'], ['sql', 'SQL avanzado', 'fa-code']]" :key="id"
                  role="tab" :aria-selected="tab === id"
                  class="px-4 py-3 text-sm font-medium border-b-2 -mb-px transition"
                  :class="tab === id ? 'border-emerald-600 text-emerald-700' : 'border-transparent text-slate-500 hover:text-slate-800'"
                  @click="tab = id">
            <i class="fas mr-1.5" :class="icon"></i>{{ label }}
          </button>
        </div>
        <div class="flex items-center gap-2 py-2">
          <label for="limite" class="text-xs text-slate-500">Máx. filas</label>
          <input id="limite" v-model.number="limit" type="number" min="1" max="50000" class="form-control form-control-sm !w-24">
        </div>
      </div>

      <!-- Constructor -->
      <div v-show="tab === 'builder'" class="card-body space-y-5">
        <!-- Filtros -->
        <div>
          <div class="flex items-center justify-between mb-2">
            <h6 class="text-sm font-semibold text-slate-700 m-0"><i class="fas fa-filter mr-1.5 text-slate-400"></i>Filtros</h6>
            <button class="btn btn-sm btn-outline-secondary" @click="addFilter"><i class="fas fa-plus"></i>Filtro</button>
          </div>
          <p v-if="!filters.length" class="text-xs text-slate-400 m-0">Sin filtros: se usan todos los registros.</p>
          <div v-for="(f, i) in filters" :key="i" class="flex flex-wrap items-center gap-2 mb-2">
            <select v-model="f.column" class="form-select form-select-sm !w-44" @change="onFilterColumn(f)">
              <option v-for="c in fields" :key="c.name" :value="c.name">{{ c.name }}</option>
            </select>
            <select v-model="f.op" class="form-select form-select-sm !w-36">
              <option v-for="[op, label] in opsFor(f.column)" :key="op" :value="op">{{ label }}</option>
            </select>
            <template v-if="needsValue(f.op)">
              <select v-if="kindOf(f.column) === 'bool'" v-model="f.value" class="form-select form-select-sm !w-28">
                <option value="true">Sí</option><option value="false">No</option>
              </select>
              <input v-else v-model="f.value" :type="['in', 'not_in'].includes(f.op) ? 'text' : inputType(f.column)"
                     class="form-control form-control-sm !w-48"
                     :placeholder="['in', 'not_in'].includes(f.op) ? 'valor1, valor2, …' : 'valor'">
              <template v-if="f.op === 'between'">
                <span class="text-xs text-slate-500">y</span>
                <input v-model="f.value2" :type="inputType(f.column)" class="form-control form-control-sm !w-48" placeholder="valor">
              </template>
            </template>
            <button class="btn btn-link btn-sm text-rose-500" aria-label="Quitar filtro" @click="filters.splice(i, 1)"><i class="fas fa-times"></i></button>
          </div>
        </div>

        <div class="grid md:grid-cols-2 gap-5">
          <!-- Agrupar -->
          <div>
            <h6 class="text-sm font-semibold text-slate-700 mb-2"><i class="fas fa-layer-group mr-1.5 text-slate-400"></i>Agrupar por</h6>
            <div class="flex flex-wrap gap-1.5 mb-2">
              <span v-for="g in groupBy" :key="g" class="badge bg-primary">{{ g }}
                <button :aria-label="`Quitar ${g}`" @click="toggle(groupBy, g)"><i class="fas fa-times text-[10px]"></i></button>
              </span>
            </div>
            <select class="form-select form-select-sm" :value="''" @change="e => { if (e.target.value) toggle(groupBy, e.target.value); e.target.value = '' }">
              <option value="">+ agregar columna…</option>
              <option v-for="c in fields.filter(c => !groupBy.includes(c.name))" :key="c.name" :value="c.name">{{ c.name }}</option>
            </select>
          </div>

          <!-- Métricas -->
          <div>
            <div class="flex items-center justify-between mb-2">
              <h6 class="text-sm font-semibold text-slate-700 m-0"><i class="fas fa-calculator mr-1.5 text-slate-400"></i>Métricas</h6>
              <button class="btn btn-sm btn-outline-secondary" @click="addMetric"><i class="fas fa-plus"></i>Métrica</button>
            </div>
            <p v-if="!metrics.length" class="text-xs text-slate-400 m-0">{{ groupBy.length ? 'Sin métricas: se listan los valores distintos.' : 'Sin métricas ni agrupación: se listan los registros.' }}</p>
            <div v-for="(m, i) in metrics" :key="i" class="flex items-center gap-2 mb-2">
              <select v-model="m.func" class="form-select form-select-sm !w-40" @change="onMetricFunc(m)">
                <option v-for="[fn, label] in FUNCS" :key="fn" :value="fn">{{ label }}</option>
              </select>
              <select v-model="m.column" class="form-select form-select-sm">
                <option v-if="m.func === 'count'" value="">(todas las filas)</option>
                <option v-for="c in metricCols(m.func)" :key="c.name" :value="c.name">{{ c.name }}</option>
              </select>
              <button class="btn btn-link btn-sm text-rose-500" aria-label="Quitar métrica" @click="metrics.splice(i, 1)"><i class="fas fa-times"></i></button>
            </div>
          </div>
        </div>

        <div class="grid md:grid-cols-2 gap-5">
          <!-- Columnas (solo sin agrupar) -->
          <div v-if="!aggregated">
            <h6 class="text-sm font-semibold text-slate-700 mb-2"><i class="fas fa-table-columns mr-1.5 text-slate-400"></i>Columnas a mostrar</h6>
            <div class="flex flex-wrap gap-1.5 mb-2">
              <span v-for="c in columns" :key="c" class="badge bg-secondary">{{ c }}
                <button :aria-label="`Quitar ${c}`" @click="toggle(columns, c)"><i class="fas fa-times text-[10px]"></i></button>
              </span>
              <span v-if="!columns.length" class="text-xs text-slate-400">Todas</span>
            </div>
            <select class="form-select form-select-sm" :value="''" @change="e => { if (e.target.value) toggle(columns, e.target.value); e.target.value = '' }">
              <option value="">+ elegir columna…</option>
              <option v-for="c in fields.filter(c => !columns.includes(c.name))" :key="c.name" :value="c.name">{{ c.name }}</option>
            </select>
          </div>
          <!-- Orden -->
          <div>
            <h6 class="text-sm font-semibold text-slate-700 mb-2"><i class="fas fa-arrow-down-wide-short mr-1.5 text-slate-400"></i>Ordenar por</h6>
            <div class="flex gap-2">
              <select v-model="orderBy.column" class="form-select form-select-sm">
                <option value="">(sin orden)</option>
                <option v-for="c in outputColumns" :key="c" :value="c">{{ c }}</option>
              </select>
              <select v-model="orderBy.dir" class="form-select form-select-sm !w-36">
                <option value="desc">Mayor a menor</option>
                <option value="asc">Menor a mayor</option>
              </select>
            </div>
          </div>
        </div>

        <div class="flex justify-between items-center gap-2 pt-2 border-t border-slate-100">
          <button class="btn btn-link btn-sm" @click="resetConsulta"><i class="fas fa-rotate-left"></i>Limpiar</button>
          <button class="btn btn-primary" :disabled="running" @click="ejecutar">
            <span v-if="running" class="spinner-border spinner-border-sm"></span><i v-else class="fas fa-play"></i>Ejecutar
          </button>
        </div>
      </div>

      <!-- SQL -->
      <div v-show="tab === 'sql'" class="card-body space-y-3">
        <p class="text-xs text-slate-500 m-0">
          El archivo es la tabla <code class="px-1 rounded bg-slate-100 text-slate-800">t</code>. Solo consultas de lectura (SELECT / WITH), dialecto DuckDB.
          Ej.: <code class="px-1 rounded bg-slate-100 text-slate-800">SELECT FINCA, sum(TALLOS) FROM t GROUP BY ALL ORDER BY 2 DESC</code>
        </p>
        <textarea v-model="sql" rows="8" spellcheck="false" aria-label="Consulta SQL"
                  class="form-control font-mono !text-[13px] leading-relaxed"
                  @keydown.ctrl.enter.prevent="ejecutar" @keydown.meta.enter.prevent="ejecutar"></textarea>
        <div>
          <span class="text-xs text-slate-500 mr-1">Columnas (clic para insertar):</span>
          <button v-for="c in fields" :key="c.name" class="badge bg-secondary hover:bg-slate-200 mr-1 mb-1" :title="c.type" @click="insertarColumna(c.name)">
            <i class="fas text-[10px] text-slate-400" :class="TYPE_ICON[c.type]"></i>{{ c.name }}
          </button>
        </div>
        <div class="flex justify-end items-center gap-3 pt-2 border-t border-slate-100">
          <span class="text-xs text-slate-400">Ctrl + Enter</span>
          <button class="btn btn-primary" :disabled="running" @click="ejecutar">
            <span v-if="running" class="spinner-border spinner-border-sm"></span><i v-else class="fas fa-play"></i>Ejecutar
          </button>
        </div>
      </div>
    </div>

    <!-- Resultados -->
    <div v-if="result" class="card">
      <div class="card-header flex-wrap">
        <div class="flex items-center gap-2 flex-wrap">
          <h5 class="text-base font-semibold text-slate-800 m-0"><i class="fas fa-table mr-2"></i>Resultado</h5>
          <span class="badge bg-success">{{ fmtInt(result.row_count) }} filas</span>
          <span v-if="result.truncated" class="badge bg-warning" title="Aumente 'Máx. filas' o exporte a Excel para ver más">
            <i class="fas fa-scissors"></i>cortado en {{ fmtInt(result.limit) }}
          </span>
          <span class="text-xs text-slate-400">{{ elapsed.toFixed(1) }} s</span>
        </div>
        <div class="flex items-center gap-2 flex-wrap">
          <input v-model="search" class="form-control form-control-sm !w-40" placeholder="Buscar en resultado…" aria-label="Buscar en resultado" @input="page = 1">
          <select v-model.number="pageSize" class="form-select form-select-sm !w-20" aria-label="Filas por página" @change="page = 1">
            <option v-for="n in [25, 50, 100, 500]" :key="n" :value="n">{{ n }}</option>
          </select>
          <button class="btn btn-sm btn-outline-primary" :disabled="downloading" @click="exportar">
            <span v-if="downloading" class="spinner-border spinner-border-sm"></span><i v-else class="fas fa-file-excel"></i>Excel
          </button>
        </div>
      </div>

      <details class="px-5 py-2 border-b border-slate-100 text-xs text-slate-500">
        <summary class="cursor-pointer select-none">SQL ejecutado</summary>
        <pre class="mt-2 p-3 rounded-lg bg-slate-50 text-slate-700 overflow-x-auto">{{ result.sql }}</pre>
        <button v-if="tab === 'builder'" class="btn btn-sm btn-outline-secondary mb-2" @click="abrirEnSql"><i class="fas fa-code"></i>Editar en SQL avanzado</button>
      </details>

      <div class="table-responsive max-h-[65vh] overflow-y-auto">
        <table class="table" style="font-size:.82rem">
          <thead class="sticky top-0 z-10">
            <tr>
              <th v-for="(c, i) in result.columns" :key="c" class="cursor-pointer select-none whitespace-nowrap hover:text-slate-800"
                  :class="isNum(i) ? 'text-right' : ''" :aria-sort="sortState.col === i ? (sortState.dir === 1 ? 'ascending' : 'descending') : 'none'"
                  @click="sortBy(i)">
                {{ c }}
                <i class="fas text-[10px] ml-1" :class="sortState.col === i ? (sortState.dir === 1 ? 'fa-sort-up text-emerald-600' : 'fa-sort-down text-emerald-600') : 'fa-sort text-slate-300'"></i>
              </th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!pageRows.length">
              <td :colspan="result.columns.length || 1" class="text-center text-slate-500 py-6">Sin resultados</td>
            </tr>
            <tr v-for="(row, r) in pageRows" :key="r">
              <td v-for="(v, i) in row" :key="i" class="!py-2 whitespace-nowrap" :class="isNum(i) ? 'text-right tabular-nums' : ''">{{ fmt(v, i) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <div class="flex items-center justify-between px-5 py-3 border-t border-slate-100">
        <small class="text-slate-500 text-xs">{{ fmtInt(filteredRows.length) }} fila{{ filteredRows.length !== 1 ? 's' : '' }} — página {{ page }} / {{ totalPages }}</small>
        <div class="flex gap-1">
          <button class="btn btn-sm btn-outline-secondary" :disabled="page === 1" aria-label="Primera página" @click="page = 1">«</button>
          <button class="btn btn-sm btn-outline-secondary" :disabled="page === 1" aria-label="Página anterior" @click="page--">‹</button>
          <button class="btn btn-sm btn-outline-secondary" :disabled="page === totalPages" aria-label="Página siguiente" @click="page++">›</button>
          <button class="btn btn-sm btn-outline-secondary" :disabled="page === totalPages" aria-label="Última página" @click="page = totalPages">»</button>
        </div>
      </div>
    </div>
  </section>
</template>
