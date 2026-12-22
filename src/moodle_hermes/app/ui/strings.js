/* Every string the window shows, in European Portuguese. No literal copy in index.html or app.js.
 *
 * Rules this file exists to keep:
 *  - PT-PT, not PT-BR: "ficheiro" (not arquivo), "guardar" (not salvar), "ecrã" (not tela),
 *    "sessão", "utilizador", "a carregar" (not "carregando").
 *  - No emoji anywhere. Status is carried by colour + shape + text, never by a pictogram.
 *  - Counts are pluralised by a function, not by string concatenation at the call site, so
 *    "1 novo" / "3 novos" cannot drift apart between two screens.
 *  - Anything that quotes Moodle data is a template with a `{}` slot and is interpolated with
 *    textContent, never innerHTML.
 */
"use strict";

const STR = {
  app: {
    title: "Moodle Hermes",
    loading: "A abrir…",
    quit: "Fechar",
    minimize: "Minimizar",
    maximize: "Maximizar",
    restore: "Restaurar",
    settings: "Definições",
    close: "Fechar",
    cancel: "Cancelar",
    back: "Voltar",
    proceed: "Continuar",
    proceedToCourses: "Escolher UCs",
    proceedToPreview: "Sincronizar",
    save: "Guardar",
    retry: "Tentar de novo",
    dismiss: "Dispensar",
    log: "Registo",
    // The topbar toggle names the theme it switches TO, never the one it is in: a button labelled
    // with the current state reads as a status badge, and people press it to check.
    themeToLight: "Mudar para modo claro",
    themeToDark: "Mudar para modo escuro",
  },

  steps: {
    one: "Destino e sessão",
    two: "UCs",
    three: "Pré-visualizar e sincronizar",
    label: "Passo {n} de 3: {name}",
  },

  destination: {
    heading: "Onde guardar",
    profile: "Perfil",
    folder: "Pasta",
    change: "Mudar…",
    noFolder: "Nenhuma pasta escolhida",
    missing: "Esta pasta não existe.",
    session: "Sessão",
    signIn: "Entrar",
    signOut: "Terminar sessão",
    signOutConfirm: "Terminar a sessão apaga o perfil do browser e obriga a entrar de novo. Continuar?",
    signingOut: "A terminar a sessão…",
    browser: "Browser",
    changeBrowser: "Alterar",
    noBrowserShort: "nenhum encontrado",
    legacyTitle: "Perfis antigos do browser",
    legacyBody: "Estes perfis ficaram dentro da pasta uni/ com a versão anterior. Ocupam {size} e já não são usados.",
    legacyAction: "Mostrar na pasta",
    legacyPath: "{path}",
  },

  session: {
    ok: "válida",
    expiring: "expira em breve",
    signed_out: "terminada",
    unknown: "por confirmar",
    active: "Sessão ativa.",
    expires: "expira a {date}",
    hint_ok: "Podes pré-visualizar sem entrar outra vez.",
    hint_expiring: "Está a acabar. Se falhar a meio, entra de novo.",
    hint_signed_out: "Entra para veres o que há de novo.",
    hint_unknown: "A pré-visualização confirma se ainda está válida.",
  },

  courses: {
    heading: "Unidades curriculares",
    hint: "Escolhe o que sincronizar. Os números são da última sincronização.",
    selectAll: "Selecionar tudo",
    selectNone: "Nenhum",
    countSelected: "{n} de {total} selecionadas",
    countNew: "{n} novos",
    none: "Ainda não há UCs. Entra e atualiza a lista.",
    refresh: "Atualizar a lista",
    refreshing: "A ler as UCs do Moodle…",
    refreshed: "Lista de UCs atualizada.",
    emptySelection: "Seleciona pelo menos uma UC.",
    mapped: "Vai para {folder}",
    unmapped: "Sem pasta em classes/: fica na _INBOX",
    newBadge: "{n} novos",
    newBadgeLabel: "{n} itens novos em {course}",
  },

  preview: {
    heading: "O que vai acontecer",
    hint: "Sincroniza direto numa passagem, ou pré-visualiza sem escrever nada.",
    // A finished run is not a forecast. The card kept saying "what will happen" and "reads
    // everything without writing anything" over a table of files that were already in the inbox
    // (28/11/2026), so the heading follows the run's phase.
    resultHeading: "O que acabou de chegar",
    resultHint: "Já está na _INBOX.",
    run: "Pré-visualizar",
    sync: "Sincronizar",
    refresh: "Atualizar",
    running: "A comparar com o que já tens…",
    nothingNew: "Nada de novo: não foi preciso descarregar nada.",
    empty: "Nada de novo desde a última vez.",
    idleHint: "Pronto para sincronizar as UCs escolhidas, ou clica em Pré-visualizar para ver primeiro sem descarregar.",
    counts: {
      all: "todos",
      new: "novo",
      revised: "revisto",
      unchanged: "igual",
      skipped: "ignorado",
      blind: "só link",
    },
    countsLabel: "novo {new} · revisto {revised} · igual {unchanged} · ignorado {skipped} · só link {blind}",
    tableHead: { course: "UC", section: "Aula", name: "Ficheiro", size: "Tamanho", kind: "O quê" },
    kind: { new: "Novo", revised: "Revisto", skipped: "Ignorado", blind: "Só link", unchanged: "Igual" },
    blindExplain: "Sem ficheiro nem página: fica só o endereço, no manifesto.",
    fileAction: "Sincronizar {n} itens",
    fileActionOne: "Sincronizar 1 item",
    autoFile: "Arrumar nas UCs depois de sincronizar",
    autoFileHint: "Move o que chegou da _INBOX para classes/.",
    autoFileOff: "Desligado: tudo fica na _INBOX.",
    truncated: "A mostrar os primeiros {n}. A sincronização trata de todos.",
  },

  syncing: {
    heading: "A sincronizar",
    cancel: "Cancelar",
    cancelling: "A cancelar…",
    course: "{name}",
    progress: "{done} de {total}",
    perCourse: "{done}/{total}",
    waiting: "A preparar…",
    courseActive: "A ler {name} ({done}/{total})…",
    targeted: "A descarregar {n} item(ns) novos, sem reler as UCs…",
  },

  done: {
    heading: "Pronto",
    // Three counts, three independent plurals. `fill` cannot pluralise, so each count goes through
    // `plural` before it is inserted: the old single template printed "1 revistos" for a single
    // revised file, and read like a template rather than a sentence (28/11/2026).
    // `unchanged` puts the verb first because "já tinhas 1" is the only form that works for one.
    summary: "{new} · {revised} · {unchanged}",
    counting: {
      new: ["{n} novo", "{n} novos"],
      revised: ["{n} revisto", "{n} revistos"],
      unchanged: ["já tinhas {n}", "já tinhas {n}"],
    },
    summaryOne: "1 novo",
    openInbox: "Abrir _INBOX",
    openClasses: "Abrir classes",
    fileNow: "Arrumar nas UCs",
    filing: "A arrumar nas UCs…",
    report: "Guardar relatório",
    reportSaved: "Relatório guardado em {path}",
    filed: "Arrumado nas UCs.",
    notFiled: "Nada foi arrumado: está tudo na _INBOX.",
    again: "Sincronizar outra vez",
    finishedIn: "Concluído em {seconds} s",
    finishedInWithSize: "Concluído em {seconds} s · {size}",
  },

  cancelled: {
    heading: "Cancelado",
    body: "O que já tinha sido transferido ficou guardado. Não há ficheiros a meio.",
    dismiss: "Fechar",
  },

  error: {
    heading: "Não deu",
    generic: "Algo falhou. O registo tem o detalhe.",
    noCourses: "Não encontrei UCs nesse ano letivo. Vê o ano em Definições.",
    openLogs: "Abrir os registos",
  },

  states: {
    first_run: {
      heading: "Bem-vindo",
      body: "Escolhe a pasta do teu uni/ e confirma o browser. Só precisas de fazer isto uma vez.",
      folder: "Pasta do uni",
      choose: "Escolher pasta…",
      chosen: "{path}",
      browser: "Browser",
      browserFound: "{name} encontrado",
      browserNone: "Nenhum browser encontrado",
      browserHint: "Usa o Edge, o Chrome ou o Brave que já tens. Não descarrego nenhum.",
      changeBrowser: "Alterar",
      year: "Ano letivo",
      yearAuto: "Automático",
      start: "Começar",
      needFolder: "Escolhe uma pasta para continuar.",
    },
    no_browser: {
      heading: "Não encontro nenhum browser",
      body: "Preciso do Edge, do Chrome ou do Brave já instalados para entrar no Moodle. Nenhum destes caminhos existia:",
      tried: "{path}",
      install: "Instalar o Edge",
      recheck: "Verificar outra vez",
    },
    uni_missing: {
      heading: "A pasta do uni não existe",
      body: "A pasta guardada em baixo desapareceu ou está noutro sítio. Escolhe-a outra vez.",
      pick: "Escolher pasta…",
    },
    session_expired: {
      heading: "A sessão terminou",
      body: "O Moodle fechou a sessão. Entra outra vez para continuar de onde ficaste.",
      signIn: "Entrar",
      back: "Voltar",
    },
    offline: {
      heading: "Sem rede",
      body: "Não consigo chegar ao Moodle. Verifica a ligação e tenta de novo.",
      retry: "Tentar de novo",
    },
    layout_changed: {
      heading: "O Moodle mudou de aspeto",
      body: "Não encontrei a estrutura habitual na UC {course}. Os seletores precisam de ser revistos — não perdi nada, mas não sei ler esta página.",
      openLogs: "Ver o registo",
    },
    config_bad: {
      heading: "A configuração estava inválida",
      body: "Guardei o ficheiro antigo ao lado e voltei aos valores por omissão.",
    },
  },

  settings: {
    heading: "Definições",
    tabs: {
      profiles: "Perfis",
      moodle: "Moodle",
      routing: "Encaminhamento",
      browser: "Browser",
      sync: "Sincronização",
    },
    moodle: {
      hint: "Configura o endereço do teu Moodle e os domínios de autenticação (SSO/IdP).",
      baseUrl: "Endereço do Moodle",
      baseUrlPlaceholder: "https://moodle.universidade.pt",
      idpTitle: "Hosts de login (IdP / SSO)",
      idpHint: "Só estes domínios (e o do Moodle) podem ser abertos durante o início de sessão.",
      idpPlaceholder: "idp.universidade.pt",
      idpAdd: "Adicionar host",
      idpRemove: "Remover este host",
      idpRemoveOf: "Remover o host {host}",
      urlInvalid: "O endereço do Moodle tem de começar por https://",
    },
    updates: {
      check: "Verificar atualizações",
      checking: "A verificar atualizações…",
      upToDate: "Tens a versão mais recente (v{version}).",
      available: "Nova versão disponível: v{latest} (atual: v{current}).",
      failed: "Não foi possível verificar atualizações agora.",
    },
    profiles: {
      hint: "Cada perfil é uma pasta uni/. O predefinido é o que abre ao arrancar.",
      name: "Nome",
      folder: "Pasta",
      makeDefault: "Predefinido",
      makeDefaultOf: "Tornar {name} o perfil predefinido",
      pickFolder: "Mudar a pasta de {name}",
      remove: "Remover",
      removeOf: "Remover o perfil {name}",
      add: "Adicionar perfil",
      newName: "Novo perfil",
      needOne: "Tem de ficar pelo menos um perfil.",
      needNameAndFolder: "Cada perfil precisa de um nome e de uma pasta.",
    },
    routing: {
      hint: "Cada código de UC vai para esta pasta dentro de classes/.",
      code: "Código",
      folder: "Pasta",
      folderOf: "Pasta do código {code}",
      add: "Adicionar código",
      remove: "Remover este código",
      removeOf: "Remover o código {code}",
    },
    browser: {
      preferred: "Browser preferido",
      auto: "Automático",
      edge: "Edge",
      chrome: "Chrome",
      brave: "Brave",
      sessionMode: "Modo de sessão",
      persistent: "Guardar a sessão entre utilizações",
      ephemeral: "Não guardar nada (pede login sempre)",
      found: "Encontrado: {name}",
      none: "Nenhum browser encontrado neste computador.",
    },
    sync: {
      delay: "Espera entre pedidos",
      delayValue: "{seconds} s",
      delayHint: "Mais espera é mais lento mas mais gentil para o Moodle. 0,3 s é o normal.",
      autoFile: "Arrumar nas UCs por omissão",
      skipOwn: "Ignorar as minhas entregas (trabalhos submetidos)",
      skipTitle: "Padrões a ignorar",
      skipHint: "Um ficheiro cujo nome começa por um destes padrões é posto de parte.",
      skipPattern: "Padrão a ignorar",
      skipAdd: "Adicionar padrão",
      skipRemove: "Remover o padrão {pattern}",
      skipRemoveNew: "Remover este padrão",
      yearHint: "Automático segue o ano letivo atual. Também podes escrever um, como 2627.",
    },
    year: "Ano letivo",
    yearAuto: "Automático",
    yearManual: "Escolher ano",
    yearInvalid: "O ano letivo tem de ter quatro dígitos, por exemplo 2627.",
    saved: "Definições guardadas.",
    saveError: "Não consegui guardar. Vê o que está assinalado.",
  },

  log: {
    open: "Mostrar o registo",
    close: "Esconder o registo",
    empty: "Ainda não há nada no registo.",
    lines: "{n} linhas",
  },

  a11y: {
    busy: "A trabalhar",
    stepDone: "concluído",
    current: "atual",
    selectCourse: "Escolher {course}",
    progressOf: "{done} de {total} ficheiros nesta UC",
  },
};

/* Pluralise a PT-PT count. `one`/`many` are templates with a {n} slot. */
function plural(n, one, many) {
  return (n === 1 ? one : many).replace("{n}", String(n));
}

/* Fill a `{}`-style template. Values are inserted as TEXT by the caller, never as markup. */
function fill(template, values) {
  return String(template).replace(/\{(\w+)\}/g, (whole, key) =>
    Object.prototype.hasOwnProperty.call(values || {}, key) ? String(values[key]) : whole);
}

/* A CLASSIC script, not a module: WebView2 refuses `type="module"` from a `file://` page (the
 * document's origin is opaque, so a module fetch is a CORS failure). These three names are the
 * whole public surface, published on `window` so app.js can use them. */
window.STR = STR;
window.plural = plural;
window.fill = fill;
