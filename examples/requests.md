# Example user requests

The user states only the analytical goal. Executors are never named.

## Scenario 1 - complete analytical report

```bash
python main.py --data data/energy_deu_fra_pol_2010_2023.csv --request-file examples/request_1_full.txt
```

`request_1_full.txt`:

> Compare the structure of electricity generation in Germany, France, and Poland from 2010 to 2023.
> Identify the most significant changes, create charts, and find information about energy-related
> events and policy decisions that may have influenced these changes.

## Scenario 2 - different objective, same dataset

```bash
python main.py --data data/energy_deu_fra_pol_2010_2023.csv --request-file examples/request_2_mix_2020_2023.txt
```

`request_2_mix_2020_2023.txt`:

> Compare the generation mix in 2020 and 2023 in Germany, France and Poland. Assess changes in the
> shares of gas, coal, nuclear and renewable generation, and investigate possible reasons for the
> differences between the countries.

Alternative:

> Compare changes in the share of renewable energy in the three countries, identify the periods with
> the most significant changes, and find information about the relevant energy projects and
> government policy measures.

## Scenario 3 - error or missing result

Same request as scenario 1, with the web search made unavailable (test-only switch):

```bash
python main.py --data data/energy_deu_fra_pol_2010_2023.csv --request-file examples/request_1_full.txt \
    --simulate-failure web_search
```

or a data-processing error:

```bash
python main.py --data data/energy_deu_fra_pol_2010_2023.csv --request-file examples/request_1_full.txt \
    --simulate-failure data
```

## Other countries / periods (the analyst is not tied to DEU/FRA/POL)

```bash
python data/prepare_data.py --countries ESP ITA GBR --start 2000 --end 2023
python main.py --data data/energy_esp_ita_gbr_2000_2023.csv \
    --request "How did coal and renewables change in Spain, Italy and the UK since 2000, and why?"
```
