import json

MIN_X = 150
MAX_X = 1850
MIN_Y = 200
MAX_Y = 950
MIN = (MIN_X ,MIN_Y)
MAX = (MAX_X, MAX_Y)
def convert_a_point(point, i):
    return ((point - MIN[i]) * 100) / (MAX[i] - MIN[i])

def points_converter(points_x_y):
    new_points = [convert_a_point(point, i) for i, point in enumerate(points_x_y)]
    return new_points        

with open ('files/cities.json', 'r') as file:
    data = json.load(file)
    for city in data:
        points = city['point']
        new_points = points_converter(points)
        print(f'new_points: {new_points}')
        print(f'type: {type(new_points)}')
        city['point'] = new_points

    else:
        with open('files/new_cities.json', 'w', encoding="utf-8") as f:
            json.dump(data, f, indent=4)


