import requests
from bs4 import BeautifulSoup

def print_secret_message(doc_url: str):
    response = requests.get(doc_url)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")
    
    # Extract table rows
    rows = soup.find_all("tr")
    
    data = []
    for row in rows[1:]:  # skip header
        cols = row.find_all("td")
        if len(cols) == 3:
            x = int(cols[0].text.strip())
            char = cols[1].text.strip()
            y = int(cols[2].text.strip())
            data.append((x, y, char))
    
    # Determine grid size
    max_x = max(x for x, _, _ in data)
    max_y = max(y for _, y, _ in data)
    
    # Create grid
    grid = [[" " for _ in range(max_x + 1)] for _ in range(max_y + 1)]
    
    # Fill grid
    for x, y, char in data:
        grid[y][x] = char
    
    # Print result
    for row in grid:
        print("".join(row))


# RUN THIS
url = "https://docs.google.com/document/d/e/2PACX-1vSvM5gDlNvt7npYHhp_XfsJvuntUhq184By5xO_pA4b_gCWeXb6dM6ZxwN8rE6S4ghUsCj2VKR21oEP/pub"
print_secret_message(url)