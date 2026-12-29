from decimal import Decimal, ROUND_HALF_UP
from django.shortcuts import render
from django.contrib.admin.views.decorators import staff_member_required
from django.db.models import Sum, Count, Avg, F, Q, Min, Max
from django.utils import timezone
from datetime import datetime, timedelta
from django.utils.timezone import make_aware
from django.conf import settings
from .models import Encomenda, Cliente, AnotacaoCliente
from .models import PalavraChave
from django.shortcuts import redirect
import json
import urllib.request
import urllib.parse

@staff_member_required
def relatorio_entregas(request):
    # --- 1. CONFIGURAÇÃO DE DATAS ---
    data_inicial_str = request.GET.get('data_inicial')
    data_final_str = request.GET.get('data_final')
    ignorar_periodo = request.GET.get('ignorar_periodo') == 'on'

    hoje = timezone.now()
    
    if not data_final_str:
        data_final_str = hoje.strftime('%Y-%m-%d')
    
    if not data_inicial_str:
        data_inicial_str = hoje.replace(day=1).strftime('%Y-%m-%d')

    try:
        dt_inicial = make_aware(datetime.strptime(data_inicial_str, '%Y-%m-%d'))
        dt_final = make_aware(datetime.strptime(data_final_str, '%Y-%m-%d').replace(hour=23, minute=59, second=59))
    except ValueError:
        dt_inicial = hoje.replace(day=1)
        dt_final = hoje

    # Aplica o filtro de descartado=False globalmente para não entrar em nenhum cálculo do Dashboard
    qs_todas = Encomenda.objects.filter(descartado=False)

    # --- 2. DADOS DO PERÍODO ---
    if ignorar_periodo:
        # Se ignorar, pega tudo
        encomendas_entregues = qs_todas.filter(status='ENTREGUE') 
        encomendas_chegadas = qs_todas 
        periodo_label = "Todo o Histórico"
    else:
        # SAÍDAS
        encomendas_entregues = qs_todas.filter(status='ENTREGUE', data_entrega__range=(dt_inicial, dt_final))
        # CHEGADAS
        encomendas_chegadas = qs_todas.filter(data_chegada__range=(dt_inicial, dt_final))
        
        periodo_label = f"{dt_inicial.strftime('%d/%m/%Y')} até {dt_final.strftime('%d/%m/%Y')}"

    # --- CÁLCULOS FINANCEIROS (CORRIGIDO) ---
    faturamento_real = encomendas_entregues.aggregate(Sum('valor_cobrado'))['valor_cobrado__sum'] or 0
    
    # Lógica de Desconto Corrigida:
    # Soma individualmente a diferença (Calculado - Cobrado) apenas quando houve desconto.
    # Isso impede que encomendas com lucro (cobrado a mais) anulem os descontos na soma total.
    descontos_dados = encomendas_entregues.filter(
        valor_calculado__gt=F('valor_cobrado')
    ).aggregate(
        total_desconto=Sum(F('valor_calculado') - F('valor_cobrado'))
    )['total_desconto'] or 0
    
    qtd_entregues = encomendas_entregues.count() 
    qtd_chegadas = encomendas_chegadas.count()   
    
    ticket_medio = (faturamento_real / qtd_entregues) if qtd_entregues > 0 else 0

    # Tempo Médio Global
    media_timedelta = qs_todas.filter(status='ENTREGUE').aggregate(media=Avg(F('data_entrega') - F('data_chegada')))['media']
    tempo_medio_dias = media_timedelta.days if media_timedelta else 0

    # Top 5 Clientes
    top_clientes = encomendas_entregues.values('cliente__nome', 'cliente__observacao') \
        .annotate(total_gasto=Sum('valor_cobrado'), qtd=Count('id')) \
        .order_by('-total_gasto')[:5]

    # Auditoria
    entregas_zeradas = encomendas_entregues.filter(Q(valor_cobrado__isnull=True) | Q(valor_cobrado=0)).count()

    # --- 3. DADOS GERAIS DO ESTOQUE ---
    pendentes = qs_todas.filter(status='PENDENTE')
    estoque_qtd = pendentes.count()
    estoque_valor_base = pendentes.aggregate(Sum('valor_base'))['valor_base__sum'] or 0
    
    # NOVO: Lista de clientes com maior volume de encomendas pendentes
    clientes_pendentes_agrupado = pendentes.values('cliente__nome', 'cliente__observacao').annotate(
        qtd_pendentes=Count('id'),
        data_mais_antiga=Min('data_chegada')
    ).order_by('-qtd_pendentes', 'cliente__nome')
    
    clientes_pendentes_list = []
    for c in clientes_pendentes_agrupado:
        dias = (hoje - c['data_mais_antiga']).days if c['data_mais_antiga'] else 0
        if dias < 0: dias = 0
        nome_exibicao = f"{c['cliente__nome']} ({c['cliente__observacao']})" if c['cliente__observacao'] else c['cliente__nome']
        clientes_pendentes_list.append({
            'nome': nome_exibicao,
            'qtd': c['qtd_pendentes'],
            'dias_mais_antiga': dias
        })

    # Alertas
    limite_critico = hoje - timedelta(days=120)
    limite_atencao = hoje - timedelta(days=30)
    
    alertas_criticos = pendentes.filter(data_chegada__lte=limite_critico).count()
    alertas_atencao = pendentes.filter(data_chegada__lte=limite_atencao, data_chegada__gt=limite_critico).count()
    
    clientes_incompletos = Cliente.objects.filter(Q(telefone__isnull=True) | Q(telefone='')).count()

    # --- 4. DADOS PARA O GRÁFICO (CORRIGIDO PARA IGNORAR FILTROS E MÊS EXATO) ---
    grafico_labels = []
    grafico_dados = []
    meses_pt = ['Jan', 'Fev', 'Mar', 'Abr', 'Mai', 'Jun', 'Jul', 'Ago', 'Set', 'Out', 'Nov', 'Dez']
    
    for i in range(5, -1, -1):
        mes_calculado = hoje.month - i
        ano_calculado = hoje.year
        
        # Ajusta caso o mês calculado caia em um ano anterior (ex: subtrair 3 meses de Janeiro)
        while mes_calculado <= 0:
            mes_calculado += 12
            ano_calculado -= 1
            
        inicio_mes = make_aware(datetime(ano_calculado, mes_calculado, 1))
        
        if mes_calculado == 12:
            prox_mes_calc = 1
            prox_ano_calc = ano_calculado + 1
        else:
            prox_mes_calc = mes_calculado + 1
            prox_ano_calc = ano_calculado
            
        fim_mes = make_aware(datetime(prox_ano_calc, prox_mes_calc, 1)) - timedelta(seconds=1)
        
        # Filtra direto no banco ignorando qualquer data do formulário principal
        soma_mes = Encomenda.objects.filter(
            status='ENTREGUE', 
            descartado=False,
            data_entrega__range=(inicio_mes, fim_mes)
        ).aggregate(Sum('valor_cobrado'))['valor_cobrado__sum'] or 0
        
        label_mes = f"{meses_pt[mes_calculado-1]}/{ano_calculado}"
        
        grafico_labels.append(label_mes)
        grafico_dados.append(float(soma_mes))

    # --- 5. ANÁLISE DETALHADA POR CLIENTE ---
    clientes_todos = Cliente.objects.all().order_by('nome')
    cliente_ids = request.GET.getlist('cliente_ids')
    
    data_inicial_cli_str = request.GET.get('data_inicial_cliente')
    data_final_cli_str = request.GET.get('data_final_cliente')
    ignorar_periodo_cli = request.GET.get('ignorar_periodo_cliente') == 'on'

    if not data_final_cli_str:
        data_final_cli_str = hoje.strftime('%Y-%m-%d')
    if not data_inicial_cli_str:
        data_inicial_cli_str = hoje.replace(day=1).strftime('%Y-%m-%d')

    try:
        dt_ini_cli = make_aware(datetime.strptime(data_inicial_cli_str, '%Y-%m-%d'))
        dt_fim_cli = make_aware(datetime.strptime(data_final_cli_str, '%Y-%m-%d').replace(hour=23, minute=59, second=59))
    except ValueError:
        dt_ini_cli = hoje.replace(day=1)
        dt_fim_cli = hoje
        
    cli_dados = None
    if cliente_ids:
        qs_cli = qs_todas.filter(cliente_id__in=cliente_ids)
        
        if ignorar_periodo_cli:
            cli_recebidas = qs_cli
            cli_retiradas = qs_cli.filter(status='ENTREGUE')
            cli_lista = qs_cli.order_by('-data_chegada')
        else:
            cli_recebidas = qs_cli.filter(data_chegada__range=(dt_ini_cli, dt_fim_cli))
            cli_retiradas = qs_cli.filter(status='ENTREGUE', data_entrega__range=(dt_ini_cli, dt_fim_cli))
            cli_lista = qs_cli.filter(
                Q(data_chegada__range=(dt_ini_cli, dt_fim_cli)) | 
                Q(status='ENTREGUE', data_entrega__range=(dt_ini_cli, dt_fim_cli))
            ).order_by('-data_chegada')
            
        cli_aguardando = qs_cli.filter(status='PENDENTE')
        
        cli_total_pago = cli_retiradas.aggregate(Sum('valor_cobrado'))['valor_cobrado__sum'] or 0
        cli_descontos = cli_retiradas.filter(valor_calculado__gt=F('valor_cobrado')).aggregate(
            total=Sum(F('valor_calculado') - F('valor_cobrado'))
        )['total'] or 0
        
        cli_media_td = cli_retiradas.aggregate(media=Avg(F('data_entrega') - F('data_chegada')))['media']
        cli_tempo_medio = cli_media_td.days if cli_media_td else 0
        
        cli_dados = {
            'qtd_recebidas': cli_recebidas.count(),
            'qtd_retiradas': cli_retiradas.count(),
            'total_pago': cli_total_pago,
            'descontos': cli_descontos,
            'tempo_medio': cli_tempo_medio,
            'aguardando': cli_aguardando.count(),
            'encomendas': cli_lista,
        }

    context = {
        'site_header': 'DROGAFOZ ENCOMENDAS',
        'title': 'Dashboard de Gestão',
        'data_inicial': data_inicial_str,
        'data_final': data_final_str,
        'ignorar_periodo': ignorar_periodo,
        'periodo_label': periodo_label,
        
        'faturamento_real': faturamento_real,
        'descontos_dados': descontos_dados,
        'ticket_medio': ticket_medio,
        'qtd_entregues': qtd_entregues, 
        'qtd_chegadas': qtd_chegadas,   
        
        'estoque_qtd': estoque_qtd,
        'estoque_valor_base': estoque_valor_base,
        'alertas_criticos': alertas_criticos,
        'alertas_atencao': alertas_atencao,
        
        'clientes_pendentes_list': clientes_pendentes_list,
        
        'tempo_medio_dias': tempo_medio_dias,
        'top_clientes': top_clientes,
        'entregas_zeradas': entregas_zeradas,
        'clientes_incompletos': clientes_incompletos,
        
        'grafico_labels': json.dumps(grafico_labels),
        'grafico_dados': json.dumps(grafico_dados),

        # Variáveis da Aba de Clientes
        'clientes_todos': clientes_todos,
        'cliente_ids_selecionados': [int(i) for i in cliente_ids if i.isdigit()],
        'data_inicial_cliente': data_inicial_cli_str,
        'data_final_cliente': data_final_cli_str,
        'ignorar_periodo_cliente': ignorar_periodo_cli,
        'cli_dados': cli_dados,
    }
    
    return render(request, 'admin/relatorio_ganhos.html', context)

def consulta_publica(request):
    # Aceita tanto POST quanto GET, mas a validação de segurança ocorre via POST
    query = request.POST.get('q') or request.GET.get('q')
    resultados = []
    total_geral = 0.0
    cliente_existe = False
    erro_recaptcha = False
    
    # Executa a busca apenas se a requisição for POST (que traz o token do reCAPTCHA)
    if query and request.method == 'POST':
        # --- 1. VALIDAÇÃO DO RECAPTCHA ENTERPRISE VIA REST API ---
        recaptcha_response = request.POST.get('g-recaptcha-response')
        
        project_id = getattr(settings, 'GOOGLE_PROJECT_ID', '')
        api_key = getattr(settings, 'GOOGLE_API_KEY', '')
        site_key = getattr(settings, 'RECAPTCHA_SITE_KEY', '')
        
        url = f'https://recaptchaenterprise.googleapis.com/v1/projects/{project_id}/assessments?key={api_key}'
        
        valores = {
            "event": {
                "token": recaptcha_response,
                "expectedAction": "LOGIN",
                "siteKey": site_key
            }
        }
        
        dados = json.dumps(valores).encode('utf-8')
        req = urllib.request.Request(url, data=dados, headers={'Content-Type': 'application/json'})
        
        try:
            resposta = urllib.request.urlopen(req)
            resultado_json = json.loads(resposta.read().decode())
            
            propriedades_token = resultado_json.get('tokenProperties', {})
            if not propriedades_token.get('valid'):
                erro_recaptcha = True
        except Exception:
            # Se houver erro de conexão com o Google, aborta a busca por segurança
            erro_recaptcha = True

        # --- 2. BUSCA NO BANCO DE DADOS (Apenas se passar pelo reCAPTCHA) ---
        if not erro_recaptcha:
            # Remove caracteres especiais para comparar apenas números
            termo_limpo = query.replace('.', '').replace('-', '').strip()
            
            # BLOQUEIO DE SEGURANÇA: Evita "força bruta" com pesquisas vazias ou muito curtas.
            if termo_limpo and len(termo_limpo) >= 4:
                # Verifica se o cliente existe no banco independentemente de ter encomendas pendentes
                cliente_existe = Cliente.objects.filter(Q(cpf=termo_limpo) | Q(rg=termo_limpo)).exists()
                
                # Busca EXATA pelo CPF ou RG. Impede SQL Injection e extração massiva em banco de dados
                qs = Encomenda.objects.filter(
                    Q(cliente__cpf=termo_limpo) | 
                    Q(cliente__rg=termo_limpo),
                    status='PENDENTE',
                    descartado=False
                ).order_by('-data_chegada')

                agora = timezone.now()

                for item in qs:
                    # 1. Calcular dias em estoque
                    dias_estoque = (agora - item.data_chegada).days
                    if dias_estoque < 0: dias_estoque = 0
                    
                    # 2. Calcular dias de atraso (após 10 dias)
                    dias_atraso = max(0, dias_estoque - 10)
                    
                    # 3. Calcular valor atualizado (+10% da taxa base por dia extra)
                    valor_base_dec = Decimal(str(item.valor_base))
                    valor_final = float((valor_base_dec + (valor_base_dec * Decimal('0.10') * dias_atraso)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))

                    # Atributos para o template
                    item.dias_display = dias_estoque
                    item.valor_final_display = valor_final
                    
                    # Flag para destacar SOMENTE se ultrapassar 10 dias (a partir do 11º dia)
                    item.is_atrasado = (dias_estoque > 10) 
                    
                    resultados.append(item)
                    total_geral = round(total_geral + valor_final, 2)
            else:
                # Se o termo digitado for muito curto (menor que 4 caracteres), anula a busca
                cliente_existe = False

    return render(request, 'publica/consulta.html', {
        'resultados': resultados, 
        'query': query,
        'total_geral': total_geral,
        'cliente_existe': cliente_existe,
        'erro_recaptcha': erro_recaptcha,
        'recaptcha_site_key': getattr(settings, 'RECAPTCHA_SITE_KEY', '')
    })

def home(request):
    return render(request, 'publica/home.html')

@staff_member_required
def gerenciar_palavras(request):
    if request.method == 'POST':
        if 'add_palavra' in request.POST:
            cliente_input = request.POST.get('cliente_palavra')
            texto_input = request.POST.get('texto_palavra')
            if cliente_input and texto_input:
                PalavraChave.objects.create(cliente=cliente_input[:255], palavra=texto_input[:255])
        elif 'del_palavra' in request.POST:
            palavra_id = request.POST.get('palavra_id')
            if palavra_id:
                PalavraChave.objects.filter(id=palavra_id).delete()
    return redirect('admin:index')

@staff_member_required
def gerenciar_anotacoes(request):
    if request.method == 'POST':
        if 'add_anotacao' in request.POST:
            cliente_id = request.POST.get('cliente_anotacao')
            texto_input = request.POST.get('texto_anotacao')
            data_hora_str = request.POST.get('data_hora_anotacao')
            
            if cliente_id and texto_input:
                try:
                    cliente_obj = Cliente.objects.get(id=cliente_id)
                    if data_hora_str:
                        try:
                            dt = make_aware(datetime.strptime(data_hora_str, '%Y-%m-%dT%H:%M'))
                        except ValueError:
                            dt = timezone.now()
                    else:
                        dt = timezone.now()
                    AnotacaoCliente.objects.create(cliente=cliente_obj, anotacao=texto_input, data_hora=dt)
                except Cliente.DoesNotExist:
                    pass
        elif 'del_anotacao' in request.POST:
            anotacao_id = request.POST.get('anotacao_id')
            if anotacao_id:
                AnotacaoCliente.objects.filter(id=anotacao_id).delete()
    return redirect('admin:index')