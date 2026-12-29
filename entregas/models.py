from decimal import Decimal, ROUND_HALF_UP
from django.db import models
from django.core.validators import RegexValidator
from django.core.exceptions import ValidationError
from django.contrib.auth.models import User
from django.utils import timezone

# --- VALIDADOR DE CPF ---
def validar_cpf_algoritmo(value):
    value = str(value)
    if not value.isdigit():
        raise ValidationError('O CPF deve conter apenas números.')
    
    if len(value) != 11:
        raise ValidationError('O CPF deve ter 11 dígitos.')
    
    if value == value[0] * len(value):
        raise ValidationError('CPF inválido.')

    for i in range(9, 11):
        val = sum((int(value[num]) * ((i + 1) - num) for num in range(0, i)))
        digit = ((val * 10) % 11) % 10
        if digit != int(value[i]):
            raise ValidationError('CPF inválido (Dígitos verificadores não conferem).')

class Cliente(models.Model):
    apenas_numeros = RegexValidator(r'^\d+$', 'Este campo deve conter apenas números (sem pontos ou traços).')

    nome = models.CharField(max_length=200)
    observacao = models.CharField(max_length=255, blank=True, null=True, verbose_name="Observação")
    
    cpf = models.CharField(
        max_length=14, unique=True, blank=True, null=True, 
        validators=[apenas_numeros, validar_cpf_algoritmo],
        error_messages={'unique': 'Já existe um cliente cadastrado com este CPF.'}
    )
    
    rg = models.CharField(max_length=20, blank=True, null=True, validators=[apenas_numeros])
    
    genero = models.CharField(max_length=20, choices=[('M', 'Masculino'), ('F', 'Feminino'), ('O', 'Outro')], blank=True, null=True)
    telefone = models.CharField(max_length=20, blank=True, null=True, verbose_name="Telefone 1")
    telefone2 = models.CharField(max_length=20, blank=True, null=True, verbose_name="Telefone 2")
    email = models.EmailField(blank=True, null=True)
    data_cadastro = models.DateTimeField(auto_now_add=True)

    def clean(self):
        # 1. Validação de Unicidade de RG (RG não pode ser igual a outro RG)
        if self.rg:
            if Cliente.objects.filter(rg=self.rg).exclude(pk=self.pk).exists():
                raise ValidationError({'rg': 'Já existe um cliente cadastrado com este RG.'})

            # 2. NOVA VALIDAÇÃO (SOLICITADA): RG não pode ser igual a um CPF existente
            # Isso impede que o RG digitado coincida com o CPF de qualquer pessoa no sistema
            if Cliente.objects.filter(cpf=self.rg).exists():
                raise ValidationError({'rg': 'Este número já está cadastrado como CPF no sistema. Por segurança, ele não pode ser usado como RG.'})

        # 3. Validação de Nome (se não tiver docs)
        if not self.cpf and not self.rg:
            if Cliente.objects.filter(nome__iexact=self.nome).exclude(pk=self.pk).exists():
                raise ValidationError('Já existe um cliente com este Nome. Informe CPF ou RG.')

    def save(self, *args, **kwargs):
        if not self.cpf: self.cpf = None
        if not self.rg: self.rg = None
        super().save(*args, **kwargs)

    # TRAVA: Proíbe deletar clientes ligados a retiradas passadas
    def delete(self, *args, **kwargs):
        if hasattr(self, 'retiradas_feitas') and self.retiradas_feitas.exists():
            raise ValidationError("Este cliente não pode ser apagado pois é responsável por uma ou mais Retiradas no histórico.")
        if self.encomenda_set.filter(retirada__isnull=False).exists():
            raise ValidationError("Este cliente possui encomendas vinculadas a uma Retirada financeira. Ele não pode ser apagado.")
        return super().delete(*args, **kwargs)

    def __str__(self):
        base = f"#{self.id} - {self.nome}" if self.id else self.nome
        if self.observacao:
            base = f"{base} ({self.observacao})"
        return f"{base} ({self.cpf})" if self.cpf else base
    
    class Meta:
        ordering = ['nome']
        verbose_name = 'Cliente'
        verbose_name_plural = 'Clientes'

# NOVA CLASSE: O RECIBO BLINDADO
class Retirada(models.Model):
    STATUS_CHOICES = [
        ('ATIVA', 'Ativa'),
        ('CANCELADA', 'Cancelada'),
    ]
    
    retirado_por = models.ForeignKey(Cliente, on_delete=models.PROTECT, related_name='retiradas_feitas', verbose_name="Retirado por")
    operador = models.ForeignKey(User, on_delete=models.PROTECT, verbose_name="Operador (Caixa)")
    data_retirada = models.DateTimeField(auto_now_add=True, verbose_name="Data e Hora da Retirada")
    valor_total = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Valor Total Cobrado")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='ATIVA', verbose_name="Status da Retirada")

    def __str__(self):
        return f"Retirada #{self.id} - {self.retirado_por.nome}"

    class Meta:
        ordering = ['-data_retirada']
        verbose_name = 'Retirada'
        verbose_name_plural = 'Histórico de Retiradas'

class Encomenda(models.Model):
    STATUS_CHOICES = [
        ('PENDENTE', 'Aguardando Retirada'),
        ('ENTREGUE', 'Entregue ao Cliente'),
    ]

    cliente = models.ForeignKey(Cliente, on_delete=models.CASCADE)
    descricao = models.CharField(max_length=200, verbose_name="Descrição da Encomenda")
    
    # CAMPO NOVO: Remetente (default removido para vir vazio no form)
    remetente = models.CharField(max_length=255, verbose_name="Remetente")
    
    observacao = models.CharField(max_length=150, blank=True, null=True, verbose_name="Observação")
    
    data_chegada = models.DateTimeField(verbose_name="Data de Chegada")
    data_entrega = models.DateTimeField(verbose_name="Data de Entrega", blank=True, null=True)
    
    valor_base = models.DecimalField(max_digits=10, decimal_places=2, default=10.00, verbose_name="Valor Base")
    
    valor_calculado = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True, verbose_name="Valor Calculado")
    
    valor_cobrado = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True, verbose_name="Valor Final Cobrado")
    
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PENDENTE')

    # CAMPO NOVO: Switch de Descarte
    descartado = models.BooleanField(default=False, verbose_name="Descartar Encomenda")

    # NOVO: Vínculo da caixa com o Recibo
    retirada = models.ForeignKey(Retirada, on_delete=models.PROTECT, blank=True, null=True, related_name='encomendas', verbose_name="Retirada Vinculada")

    def clean(self):
        if self.pk:
            try:
                old_obj = Encomenda.objects.get(pk=self.pk)
                if old_obj.retirada_id and self.retirada_id:
                    if self.descartado:
                        raise ValidationError({'descartado': 'Uma encomenda vinculada a uma Retirada não pode ser descartada.'})
                    if self.status == 'PENDENTE':
                        raise ValidationError({'status': 'Uma encomenda entregue não pode ser alterada manualmente. Cancele a Retirada associada na tela de Auditoria.'})
                    
                    if (old_obj.data_chegada != self.data_chegada or old_obj.descricao != self.descricao or 
                        old_obj.valor_base != self.valor_base or old_obj.remetente != self.remetente or 
                        old_obj.valor_cobrado != self.valor_cobrado):
                        raise ValidationError('Os dados logísticos e financeiros de uma encomenda vinculada a uma Retirada são blindados (Somente Leitura).')
            except Encomenda.DoesNotExist:
                pass

    def save(self, *args, **kwargs):
        # Se voltar para Pendente, limpa TUDO (incluindo o cobrado)
        if self.status == 'PENDENTE':
            self.data_entrega = None
            self.valor_calculado = None
            self.valor_cobrado = None 
            self.retirada = None
        
        elif self.data_entrega and self.valor_base is not None:
            dias_estoque = (self.data_entrega - self.data_chegada).days
            if dias_estoque < 0: dias_estoque = 0
            dias_atraso = max(0, dias_estoque - 10)
            valor_base_dec = Decimal(str(self.valor_base))
            self.valor_calculado = (valor_base_dec + (valor_base_dec * Decimal('0.10') * dias_atraso)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

        super().save(*args, **kwargs)

    # NOVO: Impede deletar encomendas já finalizadas
    def delete(self, *args, **kwargs):
        if self.retirada_id:
            raise ValidationError("Esta encomenda não pode ser apagada pois faz parte de uma Retirada histórica.")
        return super().delete(*args, **kwargs)

    def __str__(self):
        return f"{self.descricao} - {self.cliente.nome}"

    class Meta:
        ordering = ['cliente__nome']
        verbose_name = 'Encomenda'
        verbose_name_plural = 'Encomendas'
        # Proteção contra duplicidade exata:
        # Não permite criar outra encomenda com mesmo cliente, descrição e data exata (segundos)
        unique_together = ('cliente', 'descricao', 'data_chegada')

class PalavraChave(models.Model):
    cliente = models.CharField(max_length=255, verbose_name="Cliente")
    palavra = models.CharField(max_length=255, verbose_name="Palavra-Chave")
    data_criacao = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.cliente} - {self.palavra}"

    class Meta:
        ordering = ['-id']
        verbose_name = 'Palavra-Chave'
        verbose_name_plural = 'Palavras-Chaves'

class AnotacaoCliente(models.Model):
    cliente = models.ForeignKey(Cliente, on_delete=models.CASCADE, verbose_name="Cliente")
    anotacao = models.TextField(verbose_name="Anotação")
    data_hora = models.DateTimeField(default=timezone.now, verbose_name="Data e Hora")

    def __str__(self):
        return f"{self.cliente.nome} - {self.anotacao}"

    class Meta:
        ordering = ['-data_hora']
        verbose_name = 'Anotação de Cliente'
        verbose_name_plural = 'Anotações de Clientes'