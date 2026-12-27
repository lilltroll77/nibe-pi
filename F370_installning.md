# Inställning av NIBE F370 för reläkanal 1–3

Bilderna från F370-manualen ingår inte i repot (upphovsrätt NIBE). På arbetsdatorn ligger de i `f370_bilder/`.

## Säkerhet
- Bryt strömmen till värmepumpen med arbetsbrytaren innan du öppnar och kopplar. Manualen: ”Bryt strömmen med arbetsbrytaren innan eventuell service.” Elinstallation ska göras under överinseende av behörig elinstallatör.
- AUX-ingångarna ska styras med en **potentialfri** kontakt. Manualen säger det för både extern justering och extern blockering av värme. Använd reläets COM och NO, och koppla ingen spänning till X6.
- Dra lågspänningskabel, till exempel 0,5 mm² tvåledare, och lägg den inte närmare än 20 cm från starkströmsledningar. Manualen: oskärmade kommunikations- och givarkablar till externa anslutningar får inte förläggas närmare än 20 cm från starkströmsledningar.
- Ingångskortet AA3 sitter bakom frontluckan.

## 1. Var plintarna sitter
Ingångskortet AA3 är märkt i komponentplaceringen (manualen sidan 14).

Valbara ingångar:
- AUX1 = AA3-X6:9–10
- AUX2 = AA3-X6:11–12
- AUX3 = AA3-X6:13–14
- AUX4 = AA3-X6:15–16
- AUX5 = AA3-X6:17–18

Förslag, eftersom kanal 1 redan var planerad till AUX1:
- **AUX1, X6:9–10** – kanal 1, blockera kompressor
- **AUX2, X6:11–12** – kanal 2, extern justering
- **AUX3, X6:13–14** – kanal 3, extern blockering av värme

## 2. Koppla reläerna
Koppla varje reläkanal på **COM och NO** till de två skruvarna för sin AUX. Då är kontakten öppen när reläet är av, och F370 går normalt om Pi:n är av.

- Relä 1 COM+NO → X6:9 och X6:10
- Relä 2 COM+NO → X6:11 och X6:12
- Relä 3 COM+NO → X6:13 och X6:14

Manualens exempel på sidan 26 visar externa kontakter mot X6:9–10 och X6:11–12.

Pi-sidan är redan kopplad: pin 2 (5 V) till VCC, pin 6 (GND) till GND, pin 11 (GPIO17) till IN1, pin 13 (GPIO27) till IN2, pin 15 (GPIO22) till IN3.

## 3. Meny 5.4, mjuka in-/utgångar
Servicemenyn: stå i huvudmenyn och håll Bakåt-knappen intryckt i 7 sekunder. Gå sedan till **5.4 mjuka in-/utgångar**. Manualen säger att funktionen för använd in- eller utgång måste väljas i meny 5.4.

Välj:
- **AUX1:** blockera kompressor (samma funktion som tidigare för kanal 1). Det exakta namnet i listan kan skilja sig något från manualens rubrik ”extern blockering av tillsats och/eller kompressor”. Kontrollera på displayen.
- **AUX2:** extern justering
- **AUX3:** extern blockering av värme (på displayexemplet står ”blockera värme”)

Sluten kontakt på extern blockering av värme betyder blockerad värmedrift. Manualen: när värmeblockering är aktiverad gäller inte min. framledning.

Hur man bläddrar i just den listan står inte steg för steg i manualen. Markera raden, tryck OK och välj funktion. Kontrollera på displayen.

## 4. Meny 1.9.2, extern justering
Meny 1 → 1.9 avancerat → **1.9.2 extern justering**.

Sätt värdet till **+2**.

Manualen: när kontakten är sluten ändras temperaturen i °C om rumsgivare är ansluten och aktiverad. Om rumsgivare inte är ansluten eller inte aktiverad ställs förändringen som förskjutning av värmekurvan i steg. Värdet går att ställa mellan −10 och +10. Om din rumsgivare är aktiv är +2 alltså grader, inte kurvsteg. Kontrollera vad displayen visar.

## 5. Testa från F370
Torrkörningen på Pi:n drar inte reläerna. För att se att F370 reagerar kan du, med strömmen på och efter att kopplingen är klar, tillfälligt bygla eller låta ett relä sluta:
- Slut AUX2. Kurvan eller framledningen ska påverkas med värdet i 1.9.2. Öppna kontakten igen.
- Slut AUX3 en kort stund. Värmedriften ska blockeras. Öppna kontakten igen.
- Slut AUX1. Kompressorn ska blockeras, som tidigare planerat.

Vilken meny som visar att en AUX-ingång är aktiv står inte tydligt i de avsnitt som lästs. Titta i meny 3, INFO, till exempel 3.1 serviceinfo, och kontrollera på displayen.

Låt inte AUX3 vara sluten länge. Skriptet begränsar blockeringen, men en bygel gör det inte.

## 6. Pi:n
Låt `"dry_run": true` vara kvar tills du har kopplat och ställt in menyerna och vill att reläerna ska styras på riktigt.
